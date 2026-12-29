"""The program-file rule (2026-12-28, docs/notes/get-and-play/program-file-rule.md): a clean release carries no
program. Any program in a copy's list, of any size, refuses it for everything Static adds or
picks itself (Play, the race, Follow, ready-ahead, greedy). A hand add is still the household's say-so. A copy already
downloading when the app started, and every finished film, is never listed or removed by it.

Every name here is invented; the second fake's real shape keeps only its byte counts."""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app import fakes
from app.db import Database
from app.routers import torrents
from tests.test_fakes import MiB, _Qbit, _row, _torrent

NAMES = ("Lantern.Field.2026.1080p.WEB-DL.x264", "Lantern Field")
# The 12-28 still-frame copy, its sizes kept: a program named exactly as the copy, and a padded 33-minute clip of one
# still scene in a "readme" folder. The clip is bigger than the program, so the earlier rules let it through.
STILL_FRAME = [
    ("Lantern.Field.2026.1080p.WEB-DL.x264/Lantern.Field.2026.1080p.WEB-DL.x264.exe", 912_604_216),
    ("Lantern.Field.2026.1080p.WEB-DL.x264/readme/readme.mkv", 2_013_447_853),
]
NOTE = [
    ("Lantern.Field.2026.1080p.WEB-DL.x264/Lantern.Field.2026.1080p.WEB-DL.x264.mkv", 3 * 1024 * MiB),
    ("Lantern.Field.2026.1080p.WEB-DL.x264/GRP_DO_NOT_MIRROR.exe", 99),
]
CLEAN = NOTE[:1] + [("Lantern.Field.2026.1080p.WEB-DL.x264/GRP.nfo", 3_000)]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    return database


def test_the_still_frame_copy_is_refused_at_static_s_add(db: Database) -> None:
    """Fails before: neither certain rule fired (no video ending in the program's name; the clip is bigger than it)."""
    assert fakes.refuse(db, "ab" * 20, STILL_FRAME, NAMES) == fakes.PROGRAM_FILE


def test_its_hash_is_seeded() -> None:
    assert "7d6bc39ae2c5c0b991a8aa56d80c919da30beb66" in fakes.SEEDED


@pytest.mark.parametrize("ending", sorted(fakes.PROGRAM))
def test_any_program_of_any_size_refuses_the_copy(db: Database, ending: str) -> None:
    """Fails before: a 99-byte "do not mirror" note beside a real film was taken (#997)."""
    files = [NOTE[0], (f"Lantern.Field.2026.1080p.WEB-DL.x264/Note.{ending}", 99)]
    assert fakes.refuse(db, "cd" * 20, files, NAMES) == fakes.PROGRAM_FILE


def test_a_clean_copy_is_still_taken(db: Database) -> None:
    """Control: a film, a note and subtitles: no program, so nothing changes."""
    assert fakes.refuse(db, "ef" * 20, CLEAN, NAMES) is None and not fakes.blocked(db, "ef" * 20)


def test_a_torrent_static_fetched_is_refused_with_the_fakes_409(db: Database) -> None:
    """Play, the race, Follow and "Get another copy" take their next copy on this 409, the path a fake already takes."""
    state = SimpleNamespace(db=db)
    content = _torrent(NAMES[0], STILL_FRAME)
    with pytest.raises(HTTPException) as caught:
        asyncio.run(torrents._refuse_fake(state, "12" * 20, content, NAMES))
    assert caught.value.status_code == 409 and caught.value.detail == fakes.REFUSED
    asyncio.run(torrents._refuse_fake(state, "34" * 20, _torrent(NAMES[0], CLEAN), NAMES))  # control: taken


def test_a_hand_add_keeps_its_copy_and_says_nothing_of_a_fake(db: Database,
                                                             caplog: pytest.LogCaptureFixture) -> None:
    """A pasted magnet or an uploaded .torrent is the household's say-so: never refused (the engine still never
    downloads the program itself). Its certain verdict is None, so no "un-listed" warning calls it a fake."""
    with caplog.at_level("WARNING", logger="app.fakes"):
        assert fakes.hand_added(db, "56" * 20, NOTE, NAMES) is None
    assert not fakes.blocked(db, "56" * 20) and fakes.overridden(db, "56" * 20)
    assert not caplog.records


def _sweep(db: Database, monkeypatch: pytest.MonkeyPatch, rows: list[dict[str, Any]],
           files: dict[str, list[tuple[str, int]]]) -> list[str]:
    removed: list[str] = []

    async def remove(_state: Any, raw: dict[str, Any]) -> bool:
        removed.append(raw["hash"])
        return True

    monkeypatch.setattr(fakes, "remove", remove)
    state = SimpleNamespace(db=db, qbit=_Qbit(rows, files), settings=SimpleNamespace(qbit_automation=True))
    asyncio.run(fakes.Sweep().once(state))
    return removed


def _static_add(db: Database, *hashes: str, kind: str = "provider") -> None:
    with db.connect() as conn:
        for h in hashes:
            conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                         "VALUES(1, ?, 'm', ?, 'n', 'admin')", (kind, h))


def test_the_sweep_lists_and_removes_a_new_magnet_add_with_a_program(db: Database,
                                                                     monkeypatch: pytest.MonkeyPatch) -> None:
    """A magnet's list arrives after the add: the sweep judges it, lists it (availability then shows it dead, so a
    Play wait moves to its next copy) and removes it once no one waits on it."""
    new, clean = "a" * 40, "b" * 40
    _static_add(db, new, clean)
    after = int(fakes.PROGRAM_RULE_SINCE) + 5
    rows = [{**_row(new), "added_on": after}, {**_row(clean), "added_on": after}]
    assert _sweep(db, monkeypatch, rows, {new: STILL_FRAME, clean: CLEAN}) == [new]
    assert fakes.listed_why(db, new) == fakes.PROGRAM_FILE and not fakes.blocked(db, clean)


def test_a_download_from_before_the_rule_is_never_touched(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """Copies already downloading for someone stay. Not listed, not removed."""
    old = "c" * 40
    _static_add(db, old)
    rows = [{**_row(old), "added_on": int(fakes.PROGRAM_RULE_SINCE) - 60}]
    assert _sweep(db, monkeypatch, rows, {old: NOTE}) == []
    assert not fakes.blocked(db, old)


def test_an_old_download_a_press_refused_is_still_not_removed(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """A later press refuses the old copy's hash (it goes to its next copy), but the download already under way
    stays where it is, and is never listed: availability keeps it alive for whoever is downloading it (#1269 r1)."""
    old = "d" * 40
    _static_add(db, old)
    assert fakes.refuse(db, old, NOTE, NAMES) == fakes.PROGRAM_FILE
    assert fakes.listed(db, [old]) == []
    rows = [{**_row(old), "added_on": int(fakes.PROGRAM_RULE_SINCE) - 60}]
    assert _sweep(db, monkeypatch, rows, {old: NOTE}) == []
    assert fakes.listed(db, [old]) == []


def test_a_copy_the_sweep_listed_is_still_swept_after_a_restart(db: Database,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """The sweep listed Static's new magnet add but kept it for a Play wait; the app restarted (a later
    ``PROGRAM_RULE_SINCE``). Its row still sweeps it once no one waits (#1269 r1, the desk's nit)."""
    kept = "9" * 40
    _static_add(db, kept)
    fakes.block(db, kept, fakes.PROGRAM_FILE)
    rows = [{**_row(kept), "added_on": int(fakes.PROGRAM_RULE_SINCE) - 60}]
    assert _sweep(db, monkeypatch, rows, {kept: NOTE}) == [kept]


def test_someone_s_own_or_a_finished_copy_is_never_touched(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    pasted, done = "e" * 40, "f" * 40
    _static_add(db, pasted, kind="magnet")
    _static_add(db, done)
    after = int(fakes.PROGRAM_RULE_SINCE) + 5
    rows = [{**_row(pasted), "added_on": after}, {**_row(done, 1.0), "added_on": after}]
    assert _sweep(db, monkeypatch, rows, {pasted: NOTE, done: NOTE}) == []
    assert not fakes.blocked(db, pasted) and not fakes.blocked(db, done)
