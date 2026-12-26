"""Day 20, server 2: pentest PT-68 (docs/SECURITY.md "Day 20: PT-68").

A member's magnets that never get their details each kept a metadata guard (PT-60). Every guard read qBittorrent's
list every 2 s and parsed the shared cached answer again, then asked for its own file list (a 128-entry read cache
that thrashed past 128 guards). 394 such magnets in 3.5 min pegged the app at 100 % CPU (/api/torrents median 4 ms ->
671-798 ms) for their 30 min, and ``rewatch_metadata`` started them all again after every restart.

Now: (1) one list per poll for every guard (``torrents._GuardLists``), a file list only once a magnet's entry says its
details are in; (2) a member has at most ``GUARD_CAP`` magnets waiting for their details, one more is 429 with plain
words; (3) ``QbitClient`` parses each shared answer once and hands every reader its own copy; (4) so the guard rows a
restart reads stay at the cap. The family's path (search -> Get & play) is unchanged below the cap.
"""

from __future__ import annotations

import asyncio
import time
from concurrent.futures import ThreadPoolExecutor
from typing import Any

import httpx
import pytest
from fastapi import HTTPException

from app.qbit import QbitClient
from app.routers import torrents
from tests.conftest import FAKE_QBIT_PASS, FAKE_QBIT_USER, FakeQbit
from tests.helpers import admin_search
from tests.test_d18_security import (  # noqa: F401 - fixture
    FILM,
    FILMS,
    _asked,
    _catalog,
    _from_result,
    _magnet,
    _until,
    pack,
)
from tests.test_watch_member_view import _put


def _words(n: int) -> str:
    return f"You have {n} downloads still looking for their details. Try again once one has started."


def _waiting(state: Any, username: str) -> int:
    """The member's running guards (a guard drops its row a moment before its task ends)."""
    return sum(1 for t, k in list(torrents._waiting.items()) if k == (id(state), username) and not t.done())


def _digest(n: int) -> str:
    return f"{n:040x}"  # never one of the fixture's ("a" * 40, "b" * 40, "d" * 40)


def _counted(state: Any, monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """Every call of the client's ``torrents()`` (each one parsed the whole list before the fix)."""
    calls: list[float] = []
    listing = state.qbit.torrents

    async def spy(category: str | None = None) -> list[dict[str, Any]]:
        calls.append(time.monotonic())
        return await listing(category)

    monkeypatch.setattr(state.qbit, "torrents", spy)
    return calls


def _stuck(fake_qbit: FakeQbit, state: Any, n: int, *, rows: bool) -> list[str]:
    hashes = [_digest(i + 1) for i in range(n)]
    for i, h in enumerate(hashes):
        _put(fake_qbit, h, f"Stuck.Magnet.{i}", state="metaDL")
        fake_qbit.torrents[h]["has_metadata"] = False  # as qBittorrent 5.1's list says it
        if rows:
            torrents._keep_guard(state, h, "rowan")  # the row a stop left
    return hashes


# ----- 1. one list per poll for every guard


def test_pt68_fifty_guards_share_one_list_per_poll_and_ask_no_file_list_without_details(pack, fake_qbit,  # noqa: F811
                                                                                        monkeypatch) -> None:
    """The pentest's state after a restart: many guard rows, their magnets listed without details. Before the fix each
    guard read (and parsed) the list on its own every poll and asked for its file list: 50 guards, 50 reads a poll."""
    admin, state = pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    hashes = _stuck(fake_qbit, state, 50, rows=True)
    asked = _asked(state, monkeypatch)
    calls = _counted(state, monkeypatch)
    before = set(torrents._guarding)
    admin.portal.call(torrents.rewatch_metadata, state)
    guards = torrents._guarding - before
    assert len(guards) == 50, "every row is watched again: none skips its check"
    # CI 5432: the guards can still be starting when a fixed one-second sleep ends.
    # Observe a full second from the first list call. Startup time earns no extra calls.
    assert _until(lambda: len(calls) >= 3 and time.monotonic() - calls[0] >= 1), (
        f"expected at least three list calls and a second of observation, got {len(calls)} calls"
    )
    observed = calls.copy()
    polls = (observed[-1] - observed[0]) / torrents.METADATA_POLL
    assert len(observed) <= polls + 3, f"one list a poll for all of them, not one each: {len(observed)} in {polls:.0f}"
    assert asked == [], "no details yet: no file list asked for (was one per guard per poll)"
    # One magnet's details arrive: a folder of its own. Only its file list is asked for; it is kept and its guard ends.
    first = hashes[0]
    fake_qbit.torrents[first].update(state="downloading", has_metadata=True)
    pack["listing"][first] = [{"name": "Stuck.Magnet.0/Stuck.Magnet.0.mkv", "progress": 0.0}]
    assert _until(lambda: first not in torrents._guard_rows(state)), "checked: its row goes"
    assert set(asked) == {first} and first in fake_qbit.torrents
    # The row goes in the guard's last thread call; its task ends a loop turn later (CI 3514, arm64 under load): waited
    assert _until(lambda: sum(not g.done() for g in guards) == 49), "only that guard ended"
    assert len(torrents._guard_rows(state)) == 49


def test_pt68_a_stopping_app_leaves_every_shared_guard_s_row(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Day 19's rule with one shared list: a stop (the guards cancelled) keeps every row for the next start."""
    admin, state = pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    hashes = _stuck(fake_qbit, state, 5, rows=True)
    before = set(torrents._guarding)
    admin.portal.call(torrents.rewatch_metadata, state)
    guards = torrents._guarding - before
    time.sleep(0.2)
    admin.portal.call(lambda: [g.cancel() for g in guards])
    assert _until(lambda: all(g.done() for g in guards))
    assert sorted(torrents._guard_rows(state)) == hashes


# ----- 2. at most GUARD_CAP magnets waiting for their details, per member


def test_pt68_a_member_has_at_most_ten_magnets_waiting_for_their_details(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Ten pasted magnets with no details: the eleventh is 429 with plain words, and so is a Get & play magnet their
    page sends (it gets a guard too). One starting, or one cancelled, frees a place. The administrator has no cap."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    # The cap's rule at 10, as written (day 20 review: production's is 30; tests/test_d20_reviewfix_server.py).
    monkeypatch.setattr(torrents, "GUARD_CAP", 10)
    hashes = []
    for i in range(10):
        h = _digest(i + 1)
        assert _magnet(rowan, h, f"Stuck.Magnet.{i}").status_code == 201
        _put(fake_qbit, h, f"Stuck.Magnet.{i}", state="metaDL")
        hashes.append(h)
    added = len(fake_qbit.added)
    r = _magnet(rowan, _digest(99), "One.More")
    assert (r.status_code, r.json()["detail"]) == (429, _words(10)), "was 201: no limit but the request rate"
    assert r.headers["retry-after"] == "60"
    _catalog(admin)
    magnet = admin_search(rowan, {"provider": "catalog_fam", "q": "Family"})[0][
        "magnet_url"]
    r = _from_result(rowan, magnet)
    assert (r.status_code, r.json()["detail"]) == (429, _words(10))
    assert len(fake_qbit.added) == added, "nothing reached qBittorrent"
    assert len(torrents._guard_rows(state)) == 10, "the rows a restart reads stay at the cap (was one per paste)"
    assert _magnet(admin, _digest(98), "Admin.Own.Paste").status_code == 201, "the administrator: no cap"
    # One gets its details and starts: a place again, and Get & play from the search result works as always.
    fake_qbit.torrents[hashes[0]].update(state="downloading")
    pack["listing"][hashes[0]] = [{"name": "Stuck.Magnet.0/Stuck.Magnet.0.mkv", "progress": 0.0}]
    assert _until(lambda: len(torrents._guard_rows(state)) == 9 and _waiting(state, "rowan") == 9)
    r = _from_result(rowan, magnet)
    assert (r.status_code, r.json()["joined"], r.json()["info_hash"]) == (201, False, FILMS)
    _put(fake_qbit, FILMS, FILM)
    pack["listing"][FILMS] = [{"name": f"{FILM}/{FILM}.mkv", "progress": 0.1}]
    assert _until(lambda: FILMS not in torrents._guard_rows(state) and _waiting(state, "rowan") == 9), "checked, kept"
    assert FILMS in fake_qbit.torrents
    # Nine wait: the place Get & play's copy took is free again. Then the member cancels one stuck magnet: its guard
    # ends at the next list, and a place is free.
    assert _magnet(rowan, _digest(99), "One.More").status_code == 201
    _put(fake_qbit, _digest(99), "One.More", state="metaDL")
    assert _magnet(rowan, _digest(97), "Two.More").status_code == 429
    assert rowan.post(f"/api/torrents/{hashes[1]}/cancel").status_code == 204
    assert _until(lambda: hashes[1] not in torrents._guard_rows(state) and _waiting(state, "rowan") == 9)
    assert _magnet(rowan, _digest(97), "Two.More").status_code == 201


def test_pt68_a_burst_of_adds_can_t_pass_the_cap_together(pack, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Fifteen pastes at once while qBittorrent's add is slow: ten get in, five are 429 (the count and the hold have
    no await between them)."""
    rowan, state = pack["member"], pack["state"]
    monkeypatch.setattr(torrents, "LIST_WAIT", 60.0)  # unlisted, yet still waited for
    monkeypatch.setattr(torrents, "GUARD_CAP", 10)  # the rule at 10 (production's is 30, day 20 review)
    add = state.qbit.add_magnet

    async def slow(uri: str, **kwargs: Any) -> None:
        await asyncio.sleep(0.3)
        await add(uri, **kwargs)

    monkeypatch.setattr(state.qbit, "add_magnet", slow)
    def paste(i: int) -> tuple[int, str | None]:
        r = _magnet(rowan, _digest(i + 1), f"Burst.{i}")
        return r.status_code, r.json().get("detail")

    with ThreadPoolExecutor(15) as pool:
        answers = list(pool.map(paste, range(15)))
    assert sorted(answers, key=str) == [(201, None)] * 10 + [(429, _words(10))] * 5, answers
    assert len(fake_qbit.added) == 11  # the fixture's own magnet and ten


STATE = object()  # an app of its own


def test_pt68_the_hold_is_given_back() -> None:
    async def go() -> None:
        for _ in range(torrents.GUARD_CAP):
            torrents._guard_room(STATE, "burst-test")
        with pytest.raises(HTTPException) as refused:
            torrents._guard_room(STATE, "burst-test")
        assert (refused.value.status_code, refused.value.detail) == (429, _words(torrents.GUARD_CAP))
        for _ in range(torrents.GUARD_CAP):
            torrents._added(STATE, "burst-test")
        torrents._guard_room(STATE, "burst-test")
        torrents._added(STATE, "burst-test")

    asyncio.run(go())
    assert (id(STATE), "burst-test") not in torrents._adding


# ----- 4. the restart rows


def test_pt68_rows_left_from_before_the_cap_are_all_watched_and_hold_the_member_at_the_cap(pack, fake_qbit,  # noqa: F811
                                                                                         monkeypatch) -> None:
    """Rows a pre-cap flood left: each is still checked after a restart (none dropped unchecked), they count against
    the cap, so no row is added until they drain."""
    rowan, admin, state = pack["member"], pack["admin"], pack["state"]
    monkeypatch.setattr(torrents, "METADATA_POLL", 0.05)
    monkeypatch.setattr(torrents, "GUARD_CAP", 10)  # the rule at 10 (production's is 30, day 20 review)
    _stuck(fake_qbit, state, 12, rows=True)
    before = set(torrents._guarding)
    admin.portal.call(torrents.rewatch_metadata, state)
    assert len(torrents._guarding - before) == 12
    r = _magnet(rowan, _digest(99), "One.More")
    assert (r.status_code, r.json()["detail"]) == (429, _words(12))
    assert len(torrents._guard_rows(state)) == 12


# ----- 3. one parse per shared answer


def test_pt68_a_shared_answer_is_parsed_once_and_each_reader_gets_its_own_copy(monkeypatch) -> None:
    fake = FakeQbit()
    fake.torrents = {h: {"hash": h, "name": f"Film.{h[-1]}", "state": "metaDL"} for h in (_digest(1), _digest(2))}
    client = QbitClient("http://qbit.test", FAKE_QBIT_USER, FAKE_QBIT_PASS, transport=httpx.MockTransport(fake.handler))
    parsed: list[str] = []
    real = httpx.Response.json

    def counting(self: httpx.Response, **kwargs: Any) -> Any:
        parsed.append(self.request.url.path)
        return real(self, **kwargs)

    monkeypatch.setattr(httpx.Response, "json", counting)

    async def go() -> tuple[list[list[dict[str, Any]]], list[dict[str, Any]]]:
        try:
            lists = await asyncio.gather(*(client.torrents() for _ in range(50)))
            lists[0][0]["name"] = "changed by one reader"
            lists[0].append({"hash": "x"})
            again = await client.torrents()  # the same cached answer, within its second
            return lists, again
        finally:
            await client.aclose()

    lists, again = asyncio.run(go())
    assert parsed.count("/api/v2/torrents/info") == 1, "was 51: one parse per reader"
    assert fake.calls.count("/api/v2/torrents/info") == 1
    assert lists[1][0]["name"] == "Film.1" and again[0]["name"] == "Film.1" and len(again) == 2
    assert lists[0][0] is not lists[1][0]
