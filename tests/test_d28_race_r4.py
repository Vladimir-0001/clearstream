"""Day 28, the race's round 4 (docs/GET-AND-PLAY.md "Round 4"; app/race.py): the desk's round-3 review before
CLEARSTREAM_RACE goes on. A lazy race never hides the press's own copy listed late; "slow" is under the film's own
bitrate (1x); a removal claim is the copy's, not the hash's; and a near-empty warm the press adopted (the greedy
layer's ``Added.weak``) wakes the race at the press. The fake swarm is tests/test_d27_race.py's. Nothing is
downloaded."""

from __future__ import annotations

import json
import logging
import time
from typing import Any

import httpx
import pytest

from app import partial, race
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse): the day-27 race's flag and seconds
    MB,
    SwarmQbit,
    _ask,
    _hash,
    _press,
    _quick,
    _releases,
    _until,
    install_race_clock,
)
from tests.test_local_index import net  # noqa: F401 - the local-index fixture


class HidingQbit(SwarmQbit):
    """SwarmQbit whose list leaves out the hashes in ``hide``: the opening engine's router lists a Play add only once
    the engine does, which can take 10-20 s (``PENDING_WAIT``)."""

    def __init__(self) -> None:
        super().__init__()
        self.hide: set[str] = set()
        self.deleted: list[tuple[str, bool]] = []  # (hash, deleteFiles) per delete: ``calls`` records paths only

    def handler(self, request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/delete"):
            form = dict(httpx.QueryParams(request.content.decode()))
            self.deleted += [(d.lower(), form.get("deleteFiles") == "true") for d in form.get("hashes", "").split("|")]
        answer = super().handler(request)
        if request.url.path == "/api/v2/torrents/info" and self.hide and answer.status_code == 200:
            rows = [r for r in json.loads(answer.content) if str(r.get("hash", "")).lower() not in self.hide]
            return httpx.Response(200, json=rows)
        return answer


@pytest.fixture
def fake_qbit() -> HidingQbit:
    return HidingQbit()


@pytest.fixture(autouse=True)
def _lazy(monkeypatch, _quick) -> None:  # noqa: F811
    """The lazy rule as production has it, its seconds scaled (``_quick`` makes the day-27 tests' race eager)."""
    for name, value in {"LAZY_BYTES_AT": 30.0, "LAZY_BYTES": 1 << 20, "LAZY_RATE_AT": 30.0,
                        "LAZY_RATE_FLOOR": 512 * 1024}.items():  # (LAZY_MARGIN and UNLISTED_SECONDS: production's)
        monkeypatch.setattr(race, name, value, raising=False)


def _offered(client, own: str) -> dict[str, Any] | None:
    row = {d["hash"]: d for d in _ask(client, own)["downloads"]}.get(own)
    return row if (row or {}).get("stream") and row["stream"]["ready"] else None


def test_a_press_s_own_copy_listed_late_is_never_hidden(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """The desk's MAJOR. The press's own copy is listed nowhere for 11 s after its add (the engine lists it late); an
    unwoken race then had no copy left to judge, and once the copy came back ready its row still had no ``stream``
    ("Downloading…") until the page's own 45 s swap. Round 5: the press's own copy is never dropped from its race, so
    it is judged when it comes back and plays at its opening. (This test's lazy rule waits 30 s; production's 8 s
    wake is in tests/test_d28_race_r5.py, the desk's BLOCKER.)"""
    clock = install_race_clock(monkeypatch, fake_qbit)
    fake_qbit.busy(1)  # the list isn't empty meanwhile (a family download)
    releases = _releases(net.client)
    by_tier = {r["tier"]: _hash(r) for r in releases}
    fake_qbit.hide.add(by_tier["1080"])
    for t in by_tier.values():
        fake_qbit.speed[t], fake_qbit.peers[t] = 8 * MB, 3
    own = _press(net.client, fake_qbit, releases[0])
    # Past UNLISTED_SECONDS (and round 4's 10 s), asking as Play does while the copy is listed nowhere.
    steps = int(max(11.0, race.UNLISTED_SECONDS + 1.0) / 0.5) + 1
    for _ in range(steps):
        _ask(net.client, own)
        clock.advance(0.5)
    fake_qbit.hide.clear()  # the engine lists it now
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=fake_qbit._settle)
    row = _until(lambda: (clock.advance(0.5), _offered(net.client, own))[1], step=0.02)
    assert row and row["stream"]["media"]["rel_path"].endswith(f"{own}.mkv"), "its own copy plays at its opening"
    assert len(fake_qbit.added_links) == 1, "and nothing was raced for it"


def test_a_copy_at_its_film_s_bitrate_is_not_slow() -> None:
    """The desk's MINOR: ``LAZY_MARGIN`` 2x called a 3 MB/s film fetched at 4 MB/s "slow" (a 4K remux), so partners
    shared the line with a press that keeps up. 1x now, the bitrate ``sustainable`` judges by."""
    r = race.Race("a", "movie", "tt1", "aa" * 20)
    r.pressed_at = 100.0
    late = 100.0 + race.LAZY_RATE_AT + 1
    c = race.Copy("aa" * 20, partner=False, bitrate=3e6)
    c.samples.extend([(late - race.RATE_WINDOW + 1, 40e6), (late, 40e6 + 4e6 * (race.RATE_WINDOW - 1))])
    assert race._slow(r, c, late) is None, "4 MB/s keeps up with a 3 MB/s film"
    c.bitrate = 5e6
    assert race._slow(r, c, late) == "slow", "under its own bitrate it is"


def test_a_partner_added_again_soon_after_its_removal_is_removed_at_once(net, fake_qbit) -> None:  # noqa: F811
    """The desk's MINOR: the one-owner claim was the hash's for 60 s after a removal, so the same partner added
    again within it (a new race of the same title) was skipped by its race's removal and left downloading until the
    sweep, about 2 minutes later. The claim is the copy's now: a removal before this copy was noted is another
    copy's."""
    cs = net.client.app.state.cs
    own = _press(net.client, fake_qbit, _releases(net.client)[0])
    assert _until(lambda: own in fake_qbit.torrents, then=fake_qbit._settle), "listed"
    row = dict(fake_qbit.torrents[own])

    async def twice() -> None:
        for _ in range(2):
            fake_qbit.torrents[own] = dict(row)  # (added again: listed again)
            cs.qbit._read_cache.clear()
            r = race.Race("admin", "movie", "tt1375666", "ff" * 20)
            r.copies[own] = race.Copy(own, partner=True)  # a fresh copy of that hash in a race
            await race._remove(cs, r, own)

    with cs.db.connect() as conn:  # its own partial file, newer than its add (not a library file)
        conn.execute("UPDATE media SET mtime = ? WHERE rel_path LIKE 'race/%'", (time.time() + 60,))
    net.client.portal.call(twice)
    assert [files for d, files in fake_qbit.deleted if d == own] == [True, True], fake_qbit.deleted


def test_guard_a_weak_warm_at_the_press_wakes_the_race_at_once(net, fake_qbit, monkeypatch, caplog) -> None:  # noqa: F811
    """Guard (the lead's item 4; passes on 7b16995 too, which is the point): the greedy layer makes a near-empty warm
    the press adopted read ``held`` in that member's own answer for 30 s (``greedy.weak_at_press``, the greedy team's,
    engine-phase.md 20:57 UTC). The lazy race reads that row, so it wakes on the press's first ask, ``why: held``, and
    its partners start then, though the press's own copy has bytes and a rate (LAZY_BYTES_AT and LAZY_RATE_AT: 30 s
    here)."""
    caplog.set_level(logging.INFO, logger="app.race")
    real = partial.stream_option
    weak: set[str] = set()

    async def held(state: Any, torrent: dict[str, Any], username: str, **kwargs: Any) -> dict | None:
        option = await real(state, torrent, username, **kwargs)
        if option is not None and str(torrent["hash"]).lower() in weak:
            option = {**option, "ready": False, "held": True}  # what the greedy layer's signal makes the row say
        return option

    monkeypatch.setattr(partial, "stream_option", held)
    releases = _releases(net.client)
    for r in releases:
        fake_qbit.speed[_hash(r)], fake_qbit.peers[_hash(r)] = 0.5 * MB, 3
    weak.add(_hash(releases[0]))
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: len(fake_qbit.added_links) == 3, seconds=8, then=lambda: _ask(net.client, own)), \
        "the partners start at the press"
    woke = [r for r in caplog.records if r.getMessage() == "race woken"]
    assert woke and woke[0].why == "held" and round(woke[0].after_s * 1000) < 5000, woke


def test_guard_an_ordinary_press_is_not_weak(net, fake_qbit, monkeypatch, caplog) -> None:  # noqa: F811
    """Guard (passes before): without the greedy layer's signal, the same press doesn't wake the race."""
    clock = install_race_clock(monkeypatch, fake_qbit)
    caplog.set_level(logging.INFO, logger="app.race")
    releases = _releases(net.client)
    for r in releases:
        fake_qbit.speed[_hash(r)], fake_qbit.peers[_hash(r)] = 0.5 * MB, 3
    own = _press(net.client, fake_qbit, releases[0])
    assert _until(lambda: fake_qbit.torrents.get(own, {}).get("state") in {"downloading", "forcedDL"},
                  step=0.02, then=fake_qbit._settle)
    for _ in range(7):
        _ask(net.client, own)
        clock.advance(0.5)
    assert len(fake_qbit.added_links) == 1
    assert not [r for r in caplog.records if r.getMessage() == "race woken"]
