"""Day 37 round 4 (the desk's security review of #512 r3; docs/GET-AND-PLAY.md "Day 37", round 4).

Major 1: r3 counted every warm, at rest too, so a press 409'd over another account's warm resting in its own
``.cs-warm/<n>`` folder (it told a member WHAT another account had open: SECURITY.md rule 10) and over the presser's own
warm of another copy. A warm at rest shares no folder with anything; it counts for no one now. What r3 was for, two
copies placed in one folder, is closed by one placement at a time instead (``torrents.placing``): every add and every
adoption checks its names and places its copy under one lock, after a fresh read of the lists, and records what it
placed (``torrents.placed``) until a list shows it. m4: an opening-engine answer that isn't JSON fails open, never a
500. m3: the engine's own same-name refusal (``Engine._name_held``) is tested here (stand-in handles) and on real
libtorrent (test_opening_engine_warm.py). The opening engine's adoptions and the presser's own warm:
test_d37_r4_engine.py; qBittorrent's tagged-row cases: test_d37_followups.py and test_d37_empty_leftover_warm.py."""

from __future__ import annotations

import asyncio
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import HTTPException

from app import greedy
from app.routers import torrents
from tests.test_d18_security import MEMBERS, _magnet, pack  # noqa: F401 - pack: a fixture
from tests.test_d19_security import _upload
from tests.test_watch_member_view import _put

NAME = "Some.Film.2024.1080p.WEB-DL-GRP"


# ---- qBittorrent's warms and the press's check


def test_the_check_counts_moving_moved_and_placed_copies_never_a_warm_at_rest(pack, fake_qbit) -> None:  # noqa: F811
    """``_taken_by_others``: an adoption's tagged row moving or moved into the save path, and a copy placed moments ago
    (until a list shows it); never a tagged warm at rest in ``.cs-warm/<n>``, and never the press's own copy."""
    state, client = pack["state"], pack["member"]
    rows = {"a" * 40: ("Resting.Name", "stoppedDL", "/downloads/.cs-warm/3"),
            "b" * 40: ("Moving.Name", "moving", "/downloads/.cs-warm/4"),
            "c" * 40: ("Moved.Name", "stalledDL", "/downloads")}
    for digest, (name, st, where) in rows.items():
        _put(fake_qbit, digest, name, state=st)
        fake_qbit.torrents[digest].update(save_path=where, content_path=f"{where}/{name}", tags="cs-warm")
    torrents.placed(state, "d" * 40, {"Placed.Name"})
    taken = client.portal.call(torrents._taken_by_others, state, "9" * 40)
    assert {"Moving.Name", "Moved.Name", "Placed.Name"} <= taken, taken
    assert "Resting.Name" not in taken and ".cs-warm" not in taken
    assert "Placed.Name" not in client.portal.call(torrents._taken_by_others, state, "d" * 40), "never its own"
    _put(fake_qbit, "d" * 40, "Listed.Name")  # listed now: the list says its name from here, the record goes
    state.qbit.forget_reads()  # (the lists are read once a second)
    taken = client.portal.call(torrents._taken_by_others, state, "9" * 40)
    assert "Listed.Name" in taken and "Placed.Name" not in taken


def test_two_presses_of_different_copies_of_one_name_never_both_place(pack, fake_qbit) -> None:  # noqa: F811
    """The race (was: both checked, both added, two copies in one folder; qBittorrent lists a new magnet a moment
    after it accepts it, and this fake never does): one placement at a time, the first recorded before the second
    checks. One is added, the other refused."""
    state, client = pack["state"], pack["member"]
    added = len(fake_qbit.added)

    async def both() -> list[Any]:
        presses = [torrents._add_magnet(state, f"magnet:?xt=urn:btih:{d * 40}&dn={NAME}", d * 40, top=False,
                                        tag=None, guard=None) for d in ("1", "2")]
        return await asyncio.gather(*presses, return_exceptions=True)

    results = client.portal.call(both)
    refused = [r for r in results if isinstance(r, HTTPException)]
    assert len(fake_qbit.added) == added + 1, results
    assert len(refused) == 1 and refused[0].status_code == 409, results


def test_guard_two_presses_of_different_names_both_place(pack, fake_qbit) -> None:  # noqa: F811
    state, client = pack["state"], pack["member"]
    added = len(fake_qbit.added)

    async def both() -> list[Any]:
        return await asyncio.gather(*[
            torrents._add_magnet(state, f"magnet:?xt=urn:btih:{d * 40}&dn={NAME}.{d}", d * 40, top=False, tag=None,
                                 guard=None) for d in ("1", "2")])

    client.portal.call(both)
    assert len(fake_qbit.added) == added + 2


def test_a_place_record_lapses(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """A placed copy no list ever shows (removed at once, or the add lost) holds its name for PLACED_HOLD only."""
    state = pack["state"]
    monkeypatch.setattr(torrents, "PLACED_HOLD", 0.0)
    torrents.placed(state, "d" * 40, {NAME})
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 201


def test_a_place_record_refuses_a_member_paste(pack, fake_qbit) -> None:  # noqa: F811
    torrents.placed(pack["state"], "d" * 40, {NAME})
    assert _magnet(pack["member"], MEMBERS, NAME).status_code == 409


def test_guard_a_place_record_holds_the_listed_name_never_a_files_name(pack, fake_qbit) -> None:  # noqa: F811
    """Two packs whose episodes share a file name, uploaded back to back: the first's record holds its name (what the
    list will show), never ``E01.mkv``, so the second adds. (Was 409 on this round's first cut.)"""
    member = pack["member"]
    for name in ("First.Show.S01", "Second.Show.S01"):
        assert _upload(member, name).status_code == 201, name
    assert _magnet(member, "9" * 40, "Second.Show.S01").status_code == 409, "another copy of a name placed: refused"


def test_a_cancelled_copy_frees_its_name_at_once(pack, fake_qbit) -> None:  # noqa: F811
    """Play's cancel (and every other removal) drops the copy's record: pressing another copy of the name right after
    is added, not refused for PLACED_HOLD. (Was 409 on this round's first cut: test_pentest_downloads.py.)"""
    member = pack["member"]
    assert _magnet(member, "d" * 40, NAME).status_code == 201
    _put(fake_qbit, "d" * 40, NAME)
    assert member.post(f"/api/torrents/{'d' * 40}/cancel").status_code == 204
    assert "d" * 40 not in fake_qbit.torrents
    assert _magnet(member, "e" * 40, NAME).status_code == 201


def test_the_placement_lock_reads_the_lists_afresh(pack, fake_qbit) -> None:  # noqa: F811
    """Inside the lock the check never reads the shared second from before another's add."""
    state, client = pack["state"], pack["member"]

    async def read() -> set[str] | None:
        await state.qbit.torrents()  # fills the 1 s shared read
        _put(fake_qbit, "e" * 40, NAME)  # listed since
        async with torrents.placing(state):
            return await torrents._taken_by_others(state, "9" * 40)

    assert NAME in client.portal.call(read)


# ---- m3: the engine's own same-name refusal (stand-in handles; opening_engine.engine imports libtorrent, so these
# run where it is: the Jetson's targeted run, CI; real libtorrent's adopt: test_opening_engine_warm.py)


class _Handle:
    def __init__(self, name: str, save_path: str, *, broken: bool = False) -> None:
        self.name, self.save_path, self.broken = name, save_path, broken

    def torrent_file(self) -> Any:
        if self.broken:
            raise RuntimeError("invalid torrent handle used")
        return SimpleNamespace(files=lambda: SimpleNamespace(file_path=lambda _i: f"{self.name}/e01.mkv"))

    def status(self) -> Any:
        return SimpleNamespace(save_path=self.save_path, name=self.name)


def _entry(name: str, where: str, *, warm: bool = False, adopted_to: str = "", broken: bool = False) -> Any:
    return SimpleNamespace(handle=_Handle(name, where, broken=broken), warm=object() if warm else None,
                           save_path=where, adopted_to=adopted_to, fresh="")


def _held(entries: list[Any], mine: Any, target: str = "/downloads") -> bool:
    Engine = pytest.importorskip("opening_engine.engine").Engine
    engine = SimpleNamespace(entries={str(i): e for i, e in enumerate([mine, *entries])}, _top_name=Engine._top_name)
    return Engine._name_held(engine, mine, target)


@pytest.mark.parametrize(("other", "held"), [
    (_entry(NAME, "/downloads"), True),  # a listed copy of the name in the save path
    (_entry(NAME, "/downloads/.cs-warm/2", adopted_to="/downloads"), True),  # another adoption moving there
    (_entry(NAME, "/downloads/.cs-warm/2", warm=True), False),  # a warm at rest (round 4: was refused on r3)
    (_entry(NAME, "/downloads/Other"), False),  # another folder
    (_entry("Another.Name", "/downloads"), False),  # another name
    (_entry(NAME, "/downloads", broken=True), True),  # can't be read: can't be told apart, refused
])
def test_the_engine_refuses_an_adoption_onto_a_held_copy_of_its_name(other: Any, held: bool) -> None:
    mine = _entry(NAME, "/downloads/.cs-warm/0", warm=True)
    assert _held([other], mine) is held


def test_guard_the_engine_never_counts_the_adopting_copy_itself() -> None:
    mine = _entry(NAME, "/downloads/.cs-warm/0", warm=True)
    assert _held([], mine) is False


def test_greedy_warm_rows_leave_a_warm_at_rest_out(pack, fake_qbit) -> None:  # noqa: F811
    state, client = pack["state"], pack["member"]
    for digest, st, where in (("a" * 40, "stoppedDL", "/downloads/.cs-warm/3"), ("b" * 40, "moving",
                                                                                 "/downloads/.cs-warm/4")):
        _put(fake_qbit, digest, digest, state=st)
        fake_qbit.torrents[digest].update(save_path=where, tags="cs-warm")
    state.qbit.hidden_tag = greedy.TAG
    rows = client.portal.call(greedy.warm_rows, state)
    assert [r["hash"] for r in rows] == ["b" * 40]
