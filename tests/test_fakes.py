"""P0 #167: fake copies are refused, listed and removed; good copies with a tiny "do not mirror" program are not.

Every name here is invented. No test file holds a real program: only names and byte counts.
"""

from __future__ import annotations

import asyncio
import math
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import fakes
from app.db import Database
from app.routers import torrents as torrents_router
from tests.conftest import FakeQbit, bencode, info_hash_of

GiB, MiB = 1024**3, 1024**2
PIECE = 4 * MiB

# A good copy in the shape many good releases have: one big video, a note, subtitles and a 99-byte program telling
# mirrors not to mirror it. It must never condemn the film.
GOOD_TINY_PROGRAM = [
    ("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP/Quiet.Harbor.2019.1080p.WEBRip.x264-GRP.mp4", 3 * GiB),
    ("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP/GRP.txt", 30),
    ("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP/GRP_DO_NOT_MIRROR.exe", 99),
    ("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP/Subs/2_English.srt", 80_000),
]
# #167's shape: a short "readme" clip, a big archive and a program; nothing in it is the film.
DECOY = [
    ("Quiet.Harbor.2019.1080p.WEB-DL/Codec.Setup.Guide.mp4", 6 * MiB),
    ("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.1080p.WEB-DL.zip", int(1.4 * GiB)),
    ("Quiet.Harbor.2019.1080p.WEB-DL/Setup.Instructions.exe", 400_000),
]
BIG_PROGRAM = [
    ("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.1080p.WEB-DL.mkv", 2 * GiB),
    ("Quiet.Harbor.2019.1080p.WEB-DL/Player.Setup.exe", 3 * MiB),
]
NAMES = ("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP", "Quiet Harbor")
# The certain fake: the real one's shape (a program over 1 GB named after the film, a short decoy video). An archive
# beside a password note is only a softer sign: a real film packed in one .rar looks the same.
FAKE = [("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.1080p.WEB-DL.exe", int(1.2 * GiB)),
        ("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.Trailer.mp4", 8 * MiB)]
PASSWORD = [("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.1080p.WEB-DL.rar", int(1.8 * GiB)),
            ("Quiet.Harbor.2019.1080p.WEB-DL/Password.txt", 300)]


def test_good_copy_with_a_tiny_program_is_not_a_fake() -> None:
    assert fakes.verdict(GOOD_TINY_PROGRAM, NAMES) is None
    assert fakes.signs(GOOD_TINY_PROGRAM, NAMES) == []
    at_limit = [*GOOD_TINY_PROGRAM[:2], ("Quiet.Harbor/Big.Note.exe", fakes.BIG_PROGRAM)]
    assert fakes.verdict(at_limit, NAMES) is None


def test_a_program_posing_as_the_film_is_certain() -> None:
    # The real fake's shape (25 December; invented names): a 1.2 GB program named after the film beside a short
    # decoy video. The program carries the copy's bytes: certain.
    film_exe = [("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.1080p.WEB-DL.exe", int(1.2 * GiB)),
                ("Quiet.Harbor.2019.1080p.WEB-DL/Quiet.Harbor.2019.Trailer.mp4", 8 * MiB)]
    assert fakes.verdict(film_exe, NAMES) == "program"
    assert fakes.verdict([*film_exe, ("Quiet.Harbor.2019.1080p.WEB-DL/README.txt", 2_000)], NAMES) == "program"
    # A video ending inside a program's name; any case, either slash, a space before the real ending.
    for name in ("Quiet.Harbor.2160p.mkv.exe", "x\\Quiet.Harbor.MP4.scr", "Quiet.Harbor.avi .bat"):
        assert fakes.verdict([("Q/" + name, 5 * MiB), ("Q/Codec.Guide.mp4", 9 * MiB)], NAMES) == "program", name
    # A program alone: nothing to play and the program is the copy.
    assert fakes.verdict([("Quiet.Harbor.2019.1080p.exe", 2 * GiB)], NAMES) == "program"


def test_nothing_that_could_hold_the_film_is_certain() -> None:
    assert fakes.verdict([("Q/Sample/q-sample.mkv", 40 * MiB), ("Q/q.nfo", 3_000)], NAMES) == "novideo"
    assert fakes.verdict([("Q/Setup.lnk", 2_000), ("Q/Get.Password.url", 200)], NAMES) == "novideo"
    assert fakes.verdict([("Q/Setup.exe", 600_000), ("Q/Readme.txt", 900)], NAMES) == "novideo"


def test_a_real_film_in_an_odd_shape_is_never_certain() -> None:
    """#997 r1, the lead's brief to the reviewer: a real film the certain rule would refuse. Every shape here is one."""
    nfo = ("Q/q.nfo", 4_000)
    shapes = {
        "everything packed in one .rar": [("Q/q.rar", int(1.4 * GiB)), nfo, ("Q/q.sfv", 300)],
        "an archive beside a password note (a real film looks the same)": PASSWORD,
        "a .zip": [("Q/Quiet.Harbor.zip", 2 * GiB)],
        "rar parts": [("Q/q.rar", 50 * MiB), *((f"Q/q.r{i:02d}", 50 * MiB) for i in range(30)), nfo],
        "numbered parts": [("Q/Quiet.Harbor.mkv.001", GiB), ("Q/Quiet.Harbor.mkv.002", GiB)],
        "one small file named like the release, no ending": [("Quiet.Harbor.2019.1080p.WEB-DL-GRP", 1024)],
        "a small file with an ending we don't know": [("Q/Quiet.Harbor.ts2", 20 * MiB), nfo],
        "a Blu-ray folder": [("Q/BDMV/STREAM/00000.m2ts", 20 * GiB), ("Q/BDMV/index.bdmv", 300),
                             ("Q/BDMV/CLIPINF/00000.clpi", 900)],
        "a DVD folder": [("Q/VIDEO_TS/VTS_01_1.VOB", GiB), ("Q/VIDEO_TS/VIDEO_TS.IFO", 12_000)],
        "a disc image with its autorun program": [("Q/Quiet.Harbor.iso", 7 * GiB), ("Q/autorun.exe", 3 * MiB)],
        "a film in two parts": [("Q/Quiet.Harbor.CD1.avi", 700 * MiB), ("Q/Quiet.Harbor.CD2.avi", 700 * MiB)],
        "an odd container": [("Q/Quiet.Harbor.mk3d", 9 * GiB)],
        "no ending at all": [("Q/Quiet.Harbor", int(1.5 * GiB))],
        "an old .rmvb": [("Quiet.Harbor.rmvb", 400 * MiB)],
        "a big .dat": [("Q/movie.dat", int(1.2 * GiB)), ("Q/Player.Setup.exe", 2 * MiB)],
    }
    for why, files in shapes.items():
        assert fakes.verdict(files, NAMES) is None, why


def test_softer_signs_refuse_nothing() -> None:
    # A big program beside a bigger film: odd, log only.
    assert fakes.verdict(BIG_PROGRAM, NAMES) is None
    assert fakes.signs(BIG_PROGRAM, NAMES) == ["program"]
    # #167's other shape: a lone short clip whose name shares no word with the film, a big archive, a program.
    assert fakes.verdict(DECOY, NAMES) is None
    assert "decoy" in fakes.signs(DECOY, NAMES)
    blob = [("Quiet.Harbor.2019.1080p.WEB-DL/Codec.Setup.Guide.mp4", 6 * MiB),
            ("Quiet.Harbor.2019.1080p.WEB-DL/payload.dat", int(1.4 * GiB))]
    assert fakes.verdict(blob, NAMES) is None
    assert "decoy" in fakes.signs(blob, NAMES)
    # A "4K" copy far too small for one.
    small = [("Quiet.Harbor.2019.2160p.WEB/Quiet.Harbor.2019.2160p.mkv", 900 * MiB)]
    assert fakes.verdict(small, NAMES) is None
    assert fakes.signs(small, ("Quiet.Harbor.2019.2160p.WEB", "Quiet Harbor")) == ["small-4k"]


def test_good_copies_are_never_certain_fakes() -> None:
    foreign = [("Der.Stille.Hafen.2019.German.1080p.WEB/Der.Stille.Hafen.mkv", 2 * GiB),
               ("Der.Stille.Hafen.2019.German.1080p.WEB/de.srt", 70_000)]
    assert fakes.verdict(foreign, ("Der.Stille.Hafen.2019.German.1080p.WEB", "Quiet Harbor")) is None
    assert fakes.signs(foreign, ("Der.Stille.Hafen.2019.German.1080p.WEB", "Quiet Harbor")) == []
    assert fakes.verdict([("q.h.2019.mkv", 2 * GiB)], NAMES) is None
    extras = [("Quiet.Harbor/Quiet.Harbor.2019.mkv", 700 * MiB), ("Quiet.Harbor/Extras.iso", 2 * GiB)]
    assert fakes.verdict(extras, NAMES) is None
    two = [("S/E01.mkv", 5 * MiB), ("S/E02.mkv", 5 * MiB), ("S/S.rar", GiB)]
    assert fakes.verdict(two, NAMES) is None
    heat = [("Long Night (1995)/a1b2c3.mkv", int(2.7 * GiB)), ("Long Night (1995)/Bonus.zip", int(3.1 * GiB)),
            ("Long Night (1995)/GRP_DO_NOT_MIRROR.exe", 99)]
    assert fakes.verdict(heat, ("Long Night (1995)", "Long Night")) is None
    # A scene release: the film in rar parts, its sample clip in a "Sample" folder. Not playable here, not a fake.
    scene = [("Long.Night.1995.1080p.BluRay.x264-GRP/x.rar", 50 * MiB),
             *((f"Long.Night.1995.1080p.BluRay.x264-GRP/x.r{i:02d}", 50 * MiB) for i in range(60)),
             ("Long.Night.1995.1080p.BluRay.x264-GRP/Sample/ami-h1080.mkv", 60 * MiB)]
    assert fakes.verdict(scene, ("Long.Night.1995.1080p.BluRay.x264-GRP", "Long Night")) is None
    parts = [("X/x.part1.rar", GiB), ("X/x.part2.rar", GiB)]
    assert fakes.verdict(parts, NAMES) is None
    # A disc image, a video the library doesn't play, a short film: never certain.
    assert fakes.verdict([("Long.Night.1995.ISO/Long.Night.iso", 7 * GiB)], NAMES) is None
    assert fakes.verdict([("Long.Night.1995.wmv", 700 * MiB)], NAMES) is None
    assert fakes.verdict([("Short.Film.2019.mkv", 40 * MiB)], NAMES) is None
    assert fakes.verdict([], NAMES) is None
    # #1243 r1: "sample" in a real film's own name (invented names, the reviewer's shapes). The library's rule: only a
    # whole word or a Sample/ folder, and never the largest video or one of 80 MiB or more.
    plural = [("Kind.Samples.2012.1080p.WEBRip.x264-GRP/Kind.Samples.2012.1080p.WEBRip.x264-GRP.mp4",
               int(1.8 * GiB)),
              ("Kind.Samples.2012.1080p.WEBRip.x264-GRP/README.txt", 900),
              ("Kind.Samples.2012.1080p.WEBRip.x264-GRP/en.srt", 80_000)]
    assert fakes.verdict(plural, ("Kind.Samples.2012.1080p.WEBRip.x264-GRP", "Kind Samples")) is None
    assert fakes.verdict([("Kind Samples (2012) [1080p].mkv", int(1.6 * GiB))], ("Kind Samples",)) is None
    word = [("Sample.Folk.2000.DVDRip/Sample.Folk.2000.DVDRip.avi", 700 * MiB),
            ("Sample.Folk.2000.DVDRip/Sample.Folk.2000.DVDRip.nfo", 4_000)]
    assert fakes.verdict(word, ("Sample.Folk.2000.DVDRip", "Sample Folk")) is None
    assert fakes.verdict([("Sample.Folk.Short.mkv", 30 * MiB)], NAMES) is None, "the largest video is the film"
    # A video under 80 MiB, smaller than the film, with "sample" as a word: the clip beside the film, as before.
    clip = [("Q/Quiet.Harbor.mkv", 2 * GiB), ("Q/quiet-harbor-sample.mkv", 30 * MiB)]
    assert fakes.verdict(clip, NAMES) is None and fakes.signs(clip, NAMES) == []


def test_the_sample_cut_off_is_the_librarys() -> None:
    from app import partial

    assert fakes.SAMPLE_BYTES == partial.SAMPLE_BYTES


def test_a_tool_beside_a_film_is_not_a_pose_nor_a_carrier() -> None:
    """#1243 r1: a digit or a non-library video ending inside a program's name is no pose, and a program bigger than
    a real film (not a short clip) beside it is a softer sign, never certain."""
    film = ("Q/Quiet.Harbor.2019.1080p.mkv", 2 * GiB)
    for tool in (("Q/Codec.Pack.v1.264.exe", 30 * MiB), ("Q/Tool.EVO.exe", 3 * MiB)):
        assert fakes.verdict([film, tool], NAMES) is None, tool[0]
    installer = [("Q/Quiet.Harbor.2019.avi", 700 * MiB), ("Q/Game.Setup.exe", int(1.5 * GiB))]
    assert fakes.verdict(installer, NAMES) is None
    assert "program" in fakes.signs(installer, NAMES), "logged for the lead's count"
    volumes = [*((f"Q/q.r{i:02d}", 15 * MiB) for i in range(40)), ("Q/q.rar", 15 * MiB), ("Q/Codec.Setup.exe", 20 * MiB)]
    assert fakes.verdict(volumes, NAMES) is None, "rar volumes together outweigh the installer"


def test_program_list_matches_the_engine() -> None:
    from opening_engine import unsafe

    assert fakes.PROGRAM == unsafe.PROGRAM
    for name in ("a.exe", "A.EXE", "dir\\b.Scr", "c.exe.", "d.mkv", "e", ".exe", "f.exe.mkv", "g.tar.gz"):
        assert fakes.is_program(name) == unsafe.is_program(name), name


def _torrent(name: str, files: list[tuple[str, int]]) -> bytes:
    total = sum(size for _path, size in files)
    return bencode({
        "announce": "http://tracker.invalid/announce",
        "info": {
            "name": name, "piece length": PIECE, "pieces": b"\x00" * 20 * max(1, math.ceil(total / PIECE)),
            "files": [{"length": size, "path": path.split("/")[1:]} for path, size in files],
        },
    })


def test_torrent_file_list_is_read_with_its_top_folder() -> None:
    content = _torrent("Quiet.Harbor.2019.1080p.WEB-DL", DECOY)
    assert fakes.torrent_files(content) == DECOY
    single = bencode({"info": {"name": "One.mkv", "length": 5, "piece length": PIECE, "pieces": b"\x00" * 20}})
    assert fakes.torrent_files(single) == [("One.mkv", 5)]


@pytest.fixture
def db(tmp_path: Path) -> Database:
    database = Database(tmp_path / "db.sqlite3")
    database.initialize()
    return database


def test_refuse_lists_a_fake_and_the_seeded_hash(db: Database) -> None:
    seeded = next(iter(fakes.SEEDED))
    assert fakes.refuse(db, seeded, None, ()) == "listed"
    assert fakes.refuse(db, "1" * 40, GOOD_TINY_PROGRAM[:1], NAMES) is None
    assert not fakes.blocked(db, "1" * 40)
    fake = "ab" * 20
    assert fakes.refuse(db, fake, FAKE, NAMES) == "program"
    tiny = [("Quiet.Harbor/Quiet.Harbor.mkv", 50 * MiB)]
    assert fakes.refuse(db, "cd" * 20, tiny, NAMES) is None and not fakes.blocked(db, "cd" * 20)  # a sign only
    assert fakes.blocked(db, fake) and fakes.blocked(db, fake.upper())
    assert fakes.refuse(db, fake, None, ()) == "listed"  # a magnet of it later: no file list needed


def test_a_hand_add_is_never_refused_and_un_lists_the_fake(authed: TestClient, fake_qbit: FakeQbit,
                                                           monkeypatch: pytest.MonkeyPatch) -> None:
    """#997 round 1: a pasted magnet or an uploaded .torrent is the household's say-so. A listed fake, a fake-shaped
    .torrent and the seeded hash all go through (201); each is un-listed and kept off the lists and the sweep."""
    monkeypatch.setattr(torrents_router, "has_free_space", lambda _path, _need: True)  # 1.2 GiB adds; see below
    cs = authed.app.state.cs  # type: ignore[attr-defined]
    content = _torrent("Quiet.Harbor.2019.1080p.WEB-DL", FAKE)
    h = info_hash_of(content).lower()
    fakes.block(cs.db, h, "decoy")
    resp = authed.post("/api/torrents/file", files={"file": ("q.torrent", content)}, data={"attest_rights": "true"})
    assert resp.status_code == 201, resp.text
    assert len(fake_qbit.added) == 1
    assert not fakes.blocked(cs.db, h) and fakes.overridden(cs.db, h)
    with cs.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM fake_copies WHERE hash=?", (h,)).fetchone() is None, "its row is gone"
    fakes.block(cs.db, h, "decoy")  # the sweep (or a later Play) judging it again lists nothing
    assert not fakes.blocked(cs.db, h)
    # A fake-shaped .torrent no one listed yet: taken too, and kept off the list.
    other = _torrent("Quiet.Harbor.2019.1080p.WEB-DL.v2", [(p.replace("WEB-DL", "WEB-DL.v2"), sz) for p, sz in FAKE])
    assert authed.post("/api/torrents/file", files={"file": ("o.torrent", other)},
                       data={"attest_rights": "true"}).status_code == 201
    assert fakes.overridden(cs.db, info_hash_of(other))
    # The seeded hash, pasted: taken, and lifted for good.
    seeded = next(iter(fakes.SEEDED))
    resp = authed.post("/api/torrents/magnet", json={"magnet": f"magnet:?xt=urn:btih:{seeded}&dn=Any",
                                                     "attest_rights": True})
    assert resp.status_code == 201, resp.text
    assert not fakes.blocked(cs.db, seeded) and fakes.listed(cs.db, [seeded]) == []


def test_static_adds_still_refuse_a_listed_fake(db: Database) -> None:
    """Play, the race, greedy and ready-ahead go through ``fakes.refuse`` (``_refuse_fake`` in ``_add_result``):
    a listed hash is still refused there; only a hand add lifts it."""
    h = "ab" * 20
    fakes.block(db, h, "decoy")
    assert fakes.refuse(db, h, None, ()) == "listed"
    assert fakes.hand_added(db, h, None, ("x",)) == "listed"
    assert fakes.refuse(db, h, None, ()) is None and fakes.refuse(db, h, FAKE, NAMES) is None
    assert fakes.hand_added(db, h, None, ("x",)) is None, "un-listed once"


def test_add_result_still_refuses_a_listed_fake() -> None:
    import inspect

    from app.routers import torrents

    src = inspect.getsource(torrents._add_result)
    assert src.count("_refuse_fake(") == 3, "Static's own adds keep the check (magnet, cached magnet, .torrent)"
    for route in (torrents.add_magnet, torrents.add_torrent_file):
        assert "_refuse_fake(" not in inspect.getsource(route), "a hand add is never refused"


def test_a_hand_add_still_takes_a_copy_with_a_tiny_program(authed: TestClient, fake_qbit: FakeQbit,
                                                       monkeypatch: pytest.MonkeyPatch) -> None:
    # The copy is film-sized (3 GiB) and the host's free space is not under test here: CI run 3883's tmpfs had under
    # 1 GB free and answered 507 after the fake rule had already let the copy through.
    monkeypatch.setattr(torrents_router, "has_free_space", lambda _path, _need: True)
    content = _torrent("Quiet.Harbor.2019.1080p.WEBRip.x264-GRP", GOOD_TINY_PROGRAM)
    # This route is a hand add, which never asks the fake rule. Static's own add refuses this copy (the owner's
    # program-file rule, docs/notes/get-and-play/program-file-rule.md), but its certain verdict stays None, so a
    # hand add's log doesn't call it a fake.
    assert fakes.verdict(GOOD_TINY_PROGRAM, NAMES) is None
    assert fakes.refuse(authed.app.state.cs.db, "2" * 40, GOOD_TINY_PROGRAM, NAMES) == fakes.PROGRAM_FILE  # type: ignore[attr-defined]
    resp = authed.post("/api/torrents/file", files={"file": ("q.torrent", content)}, data={"attest_rights": "true"})
    assert resp.status_code == 201, resp.text
    assert len(fake_qbit.added) == 1


class _Qbit:
    def __init__(self, rows: list[dict[str, Any]], files: dict[str, list[tuple[str, int]]]) -> None:
        self.rows, self._files, self.file_reads = rows, files, 0

    async def torrents(self) -> list[dict[str, Any]]:
        return self.rows

    async def files(self, h: str) -> list[dict[str, Any]]:
        self.file_reads += 1
        return [{"name": p, "size": s, "priority": 0 if p.endswith(".exe") else 1} for p, s in self._files[h]]


def _row(h: str, progress: float = 0.2) -> dict[str, Any]:
    return {"hash": h, "name": "Quiet.Harbor.2019.1080p.WEB-DL", "progress": progress, "state": "downloading",
            "has_metadata": True}


def test_sweep_removes_only_unfinished_fakes_static_added(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                          caplog: pytest.LogCaptureFixture) -> None:
    ours, theirs, good, done, waiting = "a" * 40, "b" * 40, "c" * 40, "d" * 40, "e" * 40
    pasted, warm, odd = "f" * 40, "9" * 40, "8" * 40
    with db.connect() as conn:
        for h in (ours, good, done, waiting, odd):
            conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                         "VALUES(1, 'provider', 'm', ?, 'n', 'admin')", (h,))
        # #997 round 1: a pasted magnet writes a submissions row too, but it is someone's own add.
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(1, 'magnet', 'm', ?, 'n', 'admin')", (pasted,))
    rows = [_row(ours), _row(theirs), _row(good), _row(done, 1.0), {**_row(waiting), "state": "metaDL"},
            _row(pasted), {**_row(warm), "tags": "cs-warm"}, _row(odd)]  # greedy's warm: no submissions row, its tag
    qbit = _Qbit(rows, {ours: FAKE, theirs: [("Q/Sample/q-sample.mkv", 40 * MiB), ("Q/q.nfo", 3_000)], good: GOOD_TINY_PROGRAM, pasted: FAKE, warm: FAKE,
                        odd: [("Q/q.mkv", 50 * MiB)]})  # odd: a softer sign only, logged, never listed or removed
    state = SimpleNamespace(db=db, qbit=qbit, settings=SimpleNamespace(qbit_automation=True))
    removed: list[str] = []

    async def remove(_state: Any, raw: dict[str, Any]) -> bool:
        removed.append(raw["hash"])
        return True

    monkeypatch.setattr(fakes, "remove", remove)
    sweep = fakes.Sweep()
    with caplog.at_level("INFO", logger="app.fakes"):
        assert asyncio.run(sweep.once(state)) == [ours, warm]
    assert removed == [ours, warm]
    assert fakes.blocked(db, ours) and fakes.blocked(db, warm)
    assert not fakes.blocked(db, theirs) and not fakes.blocked(db, pasted), "someone's own copy is never listed"
    assert not fakes.blocked(db, good) and not fakes.blocked(db, done) and not fakes.blocked(db, waiting)
    assert not fakes.blocked(db, odd)
    assert any(r.getMessage() == "fake sign" and getattr(r, "hash", "") == odd for r in caplog.records)
    messages = [r.getMessage() for r in caplog.records]
    assert messages.count("fake copy removed") == 2
    assert messages.count("fake copy left in place (not added by Static)") == 2  # theirs and the pasted one
    # Judged once: the next pass reads no file list again.
    reads = qbit.file_reads
    asyncio.run(sweep.once(state))
    assert qbit.file_reads == reads and removed == [ours, warm]


def test_the_warm_tag_is_greedys() -> None:
    from app import greedy

    assert fakes.WARM_TAG == greedy.TAG


def _static_fake(db: Database, h: str) -> SimpleNamespace:
    with db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(1, 'provider', 'm', ?, 'n', 'admin')", (h,))
    return SimpleNamespace(db=db, qbit=_Qbit([_row(h)], {h: FAKE}), settings=SimpleNamespace(qbit_automation=True))


def test_sweep_never_removes_a_copy_being_played(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                 caplog: pytest.LogCaptureFixture) -> None:
    """#997 round 1: a fake Static added that someone is playing or waiting on (``diskguard.playing_copies``) is
    listed and logged once, never removed under them; once play ends, the next pass removes it."""
    from app import diskguard

    h = "a" * 40
    state = _static_fake(db, h)
    playing = {h}
    monkeypatch.setattr(diskguard, "playing_copies", lambda _state: set(playing))
    removed: list[str] = []

    async def remove(_state: Any, raw: dict[str, Any]) -> bool:
        removed.append(raw["hash"])
        return True

    monkeypatch.setattr(fakes, "remove", remove)
    sweep = fakes.Sweep()
    with caplog.at_level("WARNING", logger="app.fakes"):
        assert asyncio.run(sweep.once(state)) == []
        assert asyncio.run(sweep.once(state)) == []
    assert removed == [] and fakes.blocked(db, h)
    assert [r.getMessage() for r in caplog.records].count("fake copy left in place (playing)") == 1
    playing.clear()
    assert asyncio.run(sweep.once(state)) == [h] and removed == [h]


def test_playing_copies_names_an_opened_or_read_copy() -> None:
    from app import diskguard

    gate = SimpleNamespace(openings={"AB" * 20: 1}, _reading={"cd" * 20 + ":0": 1, "ef" * 20 + ":1": 0})
    state = SimpleNamespace(_partial_gate=gate)
    assert diskguard.playing_copies(state) == {"ab" * 20, "cd" * 20}


def test_sweep_leaves_an_overridden_copy_alone(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """A hash added by hand after it was listed stays off the sweep, even with a Static row for it."""
    h = "a" * 40
    state = _static_fake(db, h)
    fakes.block(db, h, "decoy")
    assert fakes.hand_added(db, h, None, ()) == "listed"

    async def remove(_state: Any, _raw: dict[str, Any]) -> None:
        raise AssertionError("an overridden copy removed")

    monkeypatch.setattr(fakes, "remove", remove)
    assert asyncio.run(fakes.Sweep().once(state)) == []
    assert state.qbit.file_reads == 0 and not fakes.blocked(db, h)


def test_a_magnet_pasted_before_the_file_list_keeps_the_copy(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1243 r1: Static added the copy, then someone pasted its magnet before its file list arrived (nothing listed,
    no verdict yet). The paste still overrides, so the sweep never removes it once the list reads as a fake."""
    h = "a" * 40
    state = _static_fake(db, h)
    assert fakes.hand_added(db, h, None, ("Quiet.Harbor.2019.1080p.WEB-DL",)) is None
    assert fakes.overridden(db, h)

    async def remove(_state: Any, _raw: dict[str, Any]) -> None:
        raise AssertionError("a pasted copy removed")

    monkeypatch.setattr(fakes, "remove", remove)
    assert asyncio.run(fakes.Sweep().once(state)) == []
    assert not fakes.blocked(db, h)


class _PastingQbit(_Qbit):
    """qBittorrent whose answer arrives after a hand add of the copy finished (``paste_on``: which call waits)."""

    def __init__(self, db: Database, h: str, paste_on: str | None) -> None:
        super().__init__([_row(h)], {h: FAKE})
        self.db, self.h, self.paste_on, self.calls, self.deleted = db, h, paste_on, 0, []

    def _maybe_paste(self, call: str) -> None:
        if call == self.paste_on:
            fakes.hand_added(self.db, self.h, None, ("Quiet.Harbor.2019.1080p.WEB-DL",))  # the paste's own path

    async def files(self, h: str) -> list[dict[str, Any]]:
        self._maybe_paste("files")
        return await super().files(h)

    async def torrents(self) -> list[dict[str, Any]]:
        self.calls += 1
        if self.calls > 1:  # remove()'s own look, after the sweep's
            self._maybe_paste("torrents")
        return self.rows

    async def delete(self, hashes: list[str], delete_files: bool = False) -> None:
        self.deleted.extend(hashes)


@pytest.mark.parametrize("paste_on", [None, "files", "torrents"])
def test_a_paste_that_lands_while_the_sweep_waits_keeps_the_copy(db: Database, monkeypatch: pytest.MonkeyPatch,
                                                                 paste_on: str | None) -> None:
    """#1243 r2: the real ``remove``. A hand add that finishes while the sweep awaits qBittorrent (its file list, or
    remove()'s own look) wins: nothing is deleted. Control (None): with no paste the same path deletes the fake."""
    import contextlib

    from app import watch
    from app.routers import torrents as t

    h = "a" * 40
    state = _static_fake(db, h)
    state.qbit = qbit = _PastingQbit(db, h, paste_on)

    async def keeps(*_a: Any) -> bool:
        return False

    @contextlib.asynccontextmanager
    async def deleting(*_a: Any, **_k: Any) -> Any:
        yield None

    monkeypatch.setattr(t, "cleanup_keeps_files", keeps)
    monkeypatch.setattr(t, "deleting_files", deleting)
    monkeypatch.setattr(t, "unplaced", lambda *_a, **_k: None)
    monkeypatch.setattr(t, "invalidate_downloads_view", lambda *_a, **_k: None)
    monkeypatch.setattr(t, "forget_files", lambda *_a, **_k: None)
    monkeypatch.setattr(watch, "play_released", lambda *_a, **_k: None)
    monkeypatch.setattr("app.attribution.record", lambda *_a, **_k: None)
    monkeypatch.setattr("app.diskguard.playing_copies", lambda _state: set())
    got = asyncio.run(fakes.Sweep().once(state))
    if paste_on is None:
        assert got == [h] and qbit.deleted == [h], "control: the path under test does delete a fake"
        return
    assert got == [] and qbit.deleted == [], "a copy pasted meanwhile is never deleted"
    assert fakes.overridden(db, h) and not fakes.blocked(db, h)


def test_sweep_leaves_a_fake_in_place_when_automation_is_off(db: Database, monkeypatch: pytest.MonkeyPatch) -> None:
    h = "a" * 40
    with db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(1, 'provider', 'm', ?, 'n', 'admin')", (h,))
    state = SimpleNamespace(db=db, qbit=_Qbit([_row(h)], {h: FAKE}),
                            settings=SimpleNamespace(qbit_automation=False))

    async def remove(_state: Any, _raw: dict[str, Any]) -> None:
        raise AssertionError("removed with automation off")

    monkeypatch.setattr(fakes, "remove", remove)
    assert asyncio.run(fakes.Sweep().once(state)) == []
    assert fakes.blocked(db, h)


def test_ready_ahead_skips_a_fake_for_the_next_copy(monkeypatch: pytest.MonkeyPatch) -> None:
    """Ready-ahead (the next episode, binge-ahead) tries its next copy after a fake's 409, as Play does; any other
    409 still ends the try."""
    from fastapi import HTTPException

    from app import readyahead
    from app.routers import torrents

    tried: list[str] = []
    asked: list[tuple[bool, str | None, bool]] = []

    # The real keywords with their defaults (app/routers/torrents.py ``add_result``): Play's race and the add route
    # pass them, and the d8 contract wants a fake that takes exactly the calls the app makes, no more.
    async def add_result(_state: Any, _provider: str, _url: Any, _magnet: Any, title: str = "", *, top: bool = False,
                         member: str | None = None, forced: bool = False) -> str:
        tried.append(title)
        asked.append((top, member, forced))
        if title.startswith("fake"):
            raise HTTPException(409, fakes.REFUSED)
        if title == "other":
            raise HTTPException(409, "Something else.")
        return title

    monkeypatch.setattr(torrents, "add_result", add_result)

    def copy(title: str) -> dict[str, Any]:
        return {"provider": "p", "magnet_url": f"magnet:?xt=urn:btih:{'a' * 40}", "title": title}

    assert asyncio.run(readyahead._add_free(None, [copy("fake"), copy("good")])) == "good"
    assert tried == ["fake", "good"]
    assert asked == [(False, None, False)] * 2  # ready-ahead's adds: not on top, the household's, never forced
    with pytest.raises(HTTPException):
        asyncio.run(readyahead._add_free(None, [copy("other"), copy("good")]))
    tried.clear()
    with pytest.raises(HTTPException) as caught:  # every copy a fake: the last one's 409 is the answer
        asyncio.run(readyahead._add_free(None, [copy("fake1"), copy("fake2")]))
    assert caught.value.detail == fakes.REFUSED and tried == ["fake1", "fake2"]


# ----- a magnet's fake, removed by the sweep: Play's wait learns it at its next poll, not after 45 s

def test_listed_names_only_the_given_hashes_that_are_fakes(db: Database) -> None:
    fake, good, seeded = "ab" * 20, "cd" * 20, next(iter(fakes.SEEDED))
    fakes.block(db, fake, "decoy")
    fakes.block(db, "ef" * 20, "decoy")  # listed, but not asked about: never named
    assert fakes.listed(db, [fake.upper(), good, seeded, ""]) == sorted([fake, seeded])
    assert fakes.listed(db, []) == [] and fakes.listed(db, [good]) == []


AVAIL = "/api/entertainment/availability/movie/tt9100001"


def _own(db: Database, h: str, username: str) -> None:
    with db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(1, 'magnet', 'm', ?, 'n', ?)", (h, username))


def test_availability_names_the_callers_own_copies_listed_as_fakes(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """A magnet's fake is judged once its file list comes, and the sweep removes it: the copy just vanishes. Play's
    wait asks availability with its copies' hashes; the answer now says which of them were fakes. A member learns
    only of copies they added: another account's hash says nothing (pentest PT-5's rule)."""
    from app.entertainment import member_key
    from tests.test_accounts import create, member

    cs = authed.app.state.cs  # type: ignore[attr-defined]
    meta = {"meta": {
        "id": "tt9100001", "imdb_id": "tt9100001", "name": "Quiet Harbor", "releaseInfo": "2019", "type": "movie"}}
    mine, theirs, good = "a1" * 20, "b2" * 20, "c3" * 20
    create(authed, "quill")
    quill = member(authed, "quill")
    for account in ("admin", "quill"):  # availability reads each member's own catalog rows (PT-88)
        cs.entertainment._write_cache(member_key(account, "/meta/movie/tt9100001.json"), meta)
    _own(cs.db, mine, "quill")
    _own(cs.db, theirs, "admin")
    _own(cs.db, good, "quill")
    before = authed.get(AVAIL, params={"hashes": f"{mine},{good}"})
    assert before.status_code == 200, before.text
    assert "fakes" not in before.json()
    fakes.block(cs.db, mine, "decoy")
    fakes.block(cs.db, theirs, "program")
    admin = authed.get(AVAIL, params={"hashes": f"{mine},{theirs},{good}"}).json()
    assert admin["fakes"] == sorted([mine, theirs])
    own = quill.get(AVAIL, params={"hashes": f"{mine},{theirs},{good}"})
    assert own.status_code == 200, own.text
    assert own.json().get("fakes") == [mine], own.json()  # never the other account's copy
    assert "fakes" not in quill.get(AVAIL, params={"hashes": theirs}).json()


def test_a_listed_fake_changes_the_held_answer() -> None:
    """A held ask (``since``) ends when the answer changes: a copy newly listed a fake is such a change."""
    from app import watch

    answer = {"local": [], "downloads": [], "downloads_error": None, "indexing": False}
    assert watch.answer_version(answer) != watch.answer_version({**answer, "fakes": ["a1" * 20]})


def test_an_unfinished_listed_copy_is_dead_in_availability(authed: TestClient, fake_qbit: FakeQbit) -> None:
    """#997: a copy the rule listed while it downloads is dead the way wrong colours are: no stream (no Play, and the
    race never picks an error), ``wait.dead`` "fake", so Play's wait swaps to its next copy at once."""
    from app import watch
    from app.entertainment import member_key

    cs = authed.app.state.cs  # type: ignore[attr-defined]
    meta = {"meta": {
        "id": "tt9100001", "imdb_id": "tt9100001", "name": "Quiet Harbor", "releaseInfo": "2019", "type": "movie"}}
    cs.entertainment._write_cache(member_key("admin", "/meta/movie/tt9100001.json"), meta)
    fake, good = "d4" * 20, "e5" * 20
    for h in (fake, good):
        _own(cs.db, h, "admin")
        fake_qbit.torrents[h] = {"hash": h, "name": "Quiet.Harbor.2019.1080p.WEB-DL", "state": "downloading",
                                 "progress": 0.1, "size": 2 * GiB, "dlspeed": 1_000_000, "num_seeds": 5}
    fakes.block(cs.db, fake, "program")
    body = authed.get(AVAIL, params={"hashes": f"{fake},{good}"}).json()
    rows = {d["hash"]: d for d in body["downloads"]}
    assert rows[fake]["phase"] == "error" and rows[fake]["label"] == watch.FAKE_LABEL, rows[fake]
    assert rows[fake]["stream"] is None and rows[fake]["wait"]["dead"] == "fake"
    assert rows[good]["phase"] != "error" and (rows[good].get("wait") or {}).get("dead") is None
    assert body["fakes"] == [fake]
