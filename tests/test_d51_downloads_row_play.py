"""Bugfinder #322 (docs/DOWNLOADS.md "Day 51: Play in the row"): the Downloads row offers Play as the title sheet's does.

The iPhone walk on production: a running download's row had only Pause and Delete while the show sheet's row for the
same episode played it in 1 s. The row's ``ready_id`` is the sheet's own readiness (``torrents._opening_here``: the
sheet's file pick, ``partial.readiness``'s full-cache rule and its wrong-colour drop), never a second rule, read
without the sheet's writes: only for one film or one episode still coming, never for a pack, a stuck or an errored
copy. Each copy's answer is kept a while and a poll starts only a few looks (#1194 r1). A known title also gives the
row its ``page`` (the name opens it)."""

from __future__ import annotations

import asyncio
import time
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import partial, transcode
from app.entertainment import Title
from app.routers import torrents
from tests.conftest import FakeQbit
from tests.test_accounts import create, member

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

FILM, EPISODE, PACK, STUCK, FAILED, HELD, COLD = ("a1" * 20, "b2" * 20, "c3" * 20, "d4" * 20, "e5" * 20, "f6" * 20,
                                                  "a7" * 20)


def _coming(fake: FakeQbit, digest: str, name: str, **extra: Any) -> None:
    fake.torrents[digest] = {"hash": digest, "name": name, "state": "downloading", "progress": 0.084, "size": 2**30,
                             "dlspeed": 10**6, "num_seeds": 4, "num_leechs": 2, "num_complete": 4, "downloaded": 2**26,
                             "added_on": int(time.time()) - 30, "content_path": f"/downloads/{name}", **extra}


def _rows(client: TestClient) -> dict[str, dict[str, Any]]:
    client.app.state.cs.qbit._read_cache.clear()  # type: ignore[attr-defined]  # its one-second read cache
    torrents.invalidate_downloads_view()
    resp = client.get("/api/torrents")
    assert resp.status_code == 200, resp.text
    return {r["hash"]: r for r in resp.json()["torrents"]}


def _fresh_looks(client: TestClient) -> None:
    client.app.state.cs._row_openings = None  # each test's polls start without kept answers


def test_a_row_still_coming_whose_opening_is_here_plays_it(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: no ``ready_id`` (the row had only Pause and Delete). Only the ready single copies get one."""
    asked: list[tuple[str, bool]] = []

    async def opening_here(state: Any, raw: dict[str, Any], film: bool) -> int | None:
        digest = str(raw["hash"])
        asked.append((digest, film))
        if digest == FAILED:
            raise RuntimeError("qBittorrent went away")
        return {FILM: 11, EPISODE: 12}.get(digest)

    monkeypatch.setattr(torrents, "_opening_here", opening_here)
    _fresh_looks(authed)
    _coming(fake_qbit, FILM, "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP")
    _coming(fake_qbit, EPISODE, "Larkspur.S01E02.1080p.WEB.x264-GRP")
    _coming(fake_qbit, PACK, "Larkspur.S01.1080p.WEB.x264-GRP")
    _coming(fake_qbit, STUCK, "Night.of.the.Living.Dead.1968.1080p.BluRay", state="stalledDL", downloaded=0,
            num_seeds=0, num_complete=0, added_on=int(time.time()) - 86400)
    _coming(fake_qbit, FAILED, "Nosferatu.1922.1080p.BluRay.x264-GRP")
    _coming(fake_qbit, COLD, "Charade.1963.1080p.BluRay.x264-GRP")
    _coming(fake_qbit, "b8" * 20, "Detour.1945.1080p.BluRay.x264-GRP", state="error")
    rows = _rows(authed)
    assert {d: r["ready_id"] for d, r in rows.items() if r["ready_id"]} == {FILM: 11, EPISODE: 12}
    assert rows[STUCK]["stuck"] and rows[FAILED]["ready_id"] is None, "one failing copy costs only its own Play"
    looked = dict(asked)
    assert PACK not in looked and STUCK not in looked and "b8" * 20 not in looked, "a pack keeps its Downloading"
    assert (looked[FILM], looked[EPISODE]) == (True, False)


def _here(authed: TestClient, monkeypatch: pytest.MonkeyPatch, *, in_library: bool = True,
          ready: bool = True, wrong_colours: bool = False) -> tuple[Any, dict[str, Any], int | None]:
    """The real ``_opening_here`` on one film still coming: its file in the library (or not), its opening here (or
    not), its picture's colours right (or not)."""
    state = authed.app.state.cs
    name = "Some.Film.2024.1080p.WEB-DL-GRP"
    raw = {"hash": FILM, "name": name, "save_path": state.settings.qbit_save_path}
    files = [{"index": 0, "name": f"{name}/film.mkv", "size": 2**30, "progress": 0.084}]

    async def listed(_digest: str) -> list[dict[str, Any]]:
        return files

    monkeypatch.setattr(state.qbit, "files", listed)
    media_id = None
    if in_library:
        now = time.time()
        with state.db.connect() as conn:
            conn.execute("INSERT INTO media (root_index, rel_path, title, kind, mime, size, mtime, indexed_at) "
                         "VALUES (0, ?, 'Film', 'video', 'video/x-matroska', 1, ?, ?)", (f"{name}/film.mkv", now, now))
            media_id = conn.execute("SELECT id FROM media WHERE rel_path = ?", (f"{name}/film.mkv",)).fetchone()[0]
    pf = SimpleNamespace(info_hash=FILM, key="film-key", piece=lambda _offset: 0)

    async def find(_state: Any, path: Path, _raws: Any) -> Any:
        assert path == Path(state.settings.downloads_dir) / name / "film.mkv"
        return pf

    async def pieces(*_: Any) -> list[int]:
        return [2] * 8

    monkeypatch.setattr(partial, "_find", find)
    monkeypatch.setattr(partial, "gate_for", lambda _s: SimpleNamespace(pieces=SimpleNamespace(get=pieces)))
    monkeypatch.setattr(partial, "readiness", lambda *_a, **_k: {"ready": ready, "held": False})
    monkeypatch.setattr(transcode, "partial_raw", lambda key: {"probe": key})
    monkeypatch.setattr(transcode, "raw_wrong_colours", lambda probe: wrong_colours and probe == {"probe": "film-key"})

    def no_insert(*_: Any, **__: Any) -> None:
        raise AssertionError("a list's GET adds nothing to the library")

    monkeypatch.setattr(state.indexer, "index_file", no_insert)
    return state, raw, media_id


def test_the_rows_opening_is_the_sheets_rule_read_only(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1 B1/B2: the sheet's file, readiness and wrong-colour drop; a GET writes nothing."""
    state, raw, media_id = _here(authed, monkeypatch)
    assert media_id is not None
    assert asyncio.run(torrents._opening_here(state, raw, True)) == media_id
    assert asyncio.run(torrents._opening_here(state, raw, False)) == media_id, "one file: the same pick either way"


def test_a_picture_with_wrong_colours_gets_no_play_in_the_row(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1 B1: Dolby Vision without an HDR10 base is dead on the sheet (watch._film_rate): no Play here either."""
    state, raw, _ = _here(authed, monkeypatch, wrong_colours=True)
    assert asyncio.run(torrents._opening_here(state, raw, True)) is None


def test_an_opening_not_here_gets_no_play(authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    state, raw, _ = _here(authed, monkeypatch, ready=False)
    assert asyncio.run(torrents._opening_here(state, raw, True)) is None


def test_a_file_not_in_the_library_gets_no_play_and_is_not_added(
        authed: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1 B2: the sheet's look adds a file the library hasn't seen; the list's GET doesn't (index_file raises)."""
    state, raw, _ = _here(authed, monkeypatch, in_library=False)
    assert asyncio.run(torrents._opening_here(state, raw, True)) is None


def _openings(n: int) -> list[tuple[Any, dict[str, Any], bool]]:
    return [(SimpleNamespace(ready_id=None), {"hash": f"{i:02x}" * 20}, True) for i in range(n)]


def test_a_poll_starts_a_few_looks_and_keeps_each_answer(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1 B2: the page polls every 3 s. At most READY_LOOKS new looks per poll; an answer is kept
    READY_SECONDS, so the next polls look only at the copies not yet looked at."""
    looks: list[str] = []

    async def opening_here(_state: Any, raw: dict[str, Any], _film: bool) -> int:
        looks.append(raw["hash"])
        return len(looks)

    monkeypatch.setattr(torrents, "_opening_here", opening_here)
    state, rows = SimpleNamespace(), _openings(8)

    async def polls() -> None:
        await torrents._ready_openings(state, rows)
        assert len(looks) == torrents.READY_LOOKS == 6
        assert [t.ready_id is not None for t, _, _ in rows] == [True] * 6 + [False] * 2
        await torrents._ready_openings(state, rows)
        assert len(looks) == 8 and len(set(looks)) == 8, "the kept six aren't looked at again"
        assert all(t.ready_id for t, _, _ in rows)

    asyncio.run(polls())
    later = time.monotonic() + torrents.READY_SECONDS + 1
    monkeypatch.setattr(torrents.time, "monotonic", lambda: later)
    asyncio.run(torrents._ready_openings(state, rows[:2]))
    assert len(looks) == 10, "a kept answer is looked at again once it is old"


def test_a_slow_qbittorrent_never_stalls_the_list(monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1 B2: the list waits READY_WAIT for its looks; a slower one lands on a later poll."""
    async def polls() -> None:
        gate = asyncio.Event()

        async def opening_here(*_: Any) -> int:
            await gate.wait()
            return 7

        monkeypatch.setattr(torrents, "_opening_here", opening_here)
        state, rows = SimpleNamespace(), _openings(1)
        await torrents._ready_openings(state, rows)  # returns while the look still hangs: the list never waits on it
        assert rows[0][0].ready_id is None
        await torrents._ready_openings(state, rows)  # the same look is still running: not a second one
        assert len(state._row_looks) == 1
        looks = list(state._row_looks.values())
        gate.set()
        await asyncio.gather(*looks)
        await torrents._ready_openings(state, rows)
        assert rows[0][0].ready_id == 7

    asyncio.run(polls())


def test_a_members_own_running_row_plays_and_others_stay_hidden(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """#1194 r1: a member's own download (added, or joined) gets its ``ready_id`` as the administrator's does;
    another's running download is not in their list, so there is no Play for it there."""
    async def opening_here(_state: Any, raw: dict[str, Any], _film: bool) -> int | None:
        return {FILM: 21, EPISODE: 22}.get(str(raw["hash"]))

    monkeypatch.setattr(torrents, "_opening_here", opening_here)
    _fresh_looks(authed)
    create(authed, "member-a")
    create(authed, "member-b")
    a, b = member(authed, "member-a"), member(authed, "member-b")
    film = "Some.Film.2024.1080p.WEB-DL-GRP"
    magnet = {"magnet": f"magnet:?xt=urn:btih:{FILM}&dn={film}", "attest_rights": True}
    assert a.post("/api/torrents/magnet", json=magnet).status_code == 201
    _coming(fake_qbit, FILM, film, save_path="/downloads")
    _coming(fake_qbit, EPISODE, "Other.Show.S01E02.1080p.WEB.x264-GRP")  # the administrator's, not a member's
    mine = _rows(a)
    assert mine[FILM]["ready_id"] == 21 and EPISODE not in mine
    assert FILM not in _rows(b) and all(r["ready_id"] is None for r in _rows(b).values())
    joined = b.post("/api/torrents/magnet", json=magnet)
    assert joined.status_code == 201 and joined.json()["joined"] is True, joined.text
    seen = _rows(b)[torrents.opaque_id(FILM)]  # a joined row keeps the opaque id: not theirs to change
    assert seen["ready_id"] == 21 and seen["added_by"] is None, "a member who joined it may watch it: Play too"


def test_a_finished_row_keeps_its_library_play_and_no_ready_id(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    async def never(*_: Any, **__: Any) -> None:
        raise AssertionError("a finished row's Play is its library file, not an opening")

    monkeypatch.setattr(torrents, "_opening_here", never)
    _coming(fake_qbit, FILM, "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP", state="stalledUP", progress=1.0,
            completion_on=1)
    assert _rows(authed)[FILM]["ready_id"] is None


def test_a_known_titles_name_opens_its_page(
        authed: TestClient, fake_qbit: FakeQbit, monkeypatch: pytest.MonkeyPatch) -> None:
    """Before: the name was plain text. A title the catalog knows gives the row its page; an unknown one none."""
    async def cold(*_: Any, **__: Any) -> None:
        return None

    monkeypatch.setattr(torrents, "_opening_here", cold)
    sita = Title(id="tt1172203", kind="movie", title="Sita Sings the Blues", year="2008")
    monkeypatch.setattr(torrents, "download_titles",
                        lambda name, *_a, **_k: [sita] if name.startswith("Sita") else [None])
    _coming(fake_qbit, FILM, "Sita.Sings.the.Blues.2008.1080p.WEB-DL.x264-GRP")
    _coming(fake_qbit, COLD, "Some.Home.Video.2008.1080p")
    rows = _rows(authed)
    assert rows[FILM]["page"] == {"kind": "movie", "id": "tt1172203", "title": "Sita Sings the Blues",
                                  "year": "2008", "poster": None}
    assert rows[COLD]["page"] is None
