"""#380 (an owner bug, a TV press; docs/notes/get-and-play/repeat-press.md): a repeat press by the same person keeps
its race. The TV's episode card started Get & play again on every OK: a POST /keep on the live copy, then the same copy
joined. The keep orphaned the race 2.6 s in, the joins after it were never raced, and the press waited 22 s on one copy
with no backup. Now a repeat press takes the race up again (``race.rejoin``) and its partners come by the FIRST press's
clock. Old TV apps and phones send the same requests, so this holds whatever the client does.

Also: Play's planned 409 over a name already in the downloads folder says its reason on its "play add steps" line and
on its access line, so triage can pass that one reason by (not every 409).

The fake swarm is tests/test_d27_race.py's and the lazy rule tests/test_d28_race_lazy.py's, their seconds scaled down.
Nothing is downloaded."""

from __future__ import annotations

import logging
import time

import pytest

from app import race
from app.routers import torrents
from tests.helpers import wait_until
from tests.test_d27_race import (  # noqa: F401 - _quick (autouse) and fake_qbit: the day-27 race's fixtures
    MB,
    _ask,
    _hash,
    _member,
    _press,
    _quick,
    _releases,
    fake_qbit,
)
from tests.test_d28_race_lazy import BYTES_AT, _lazy  # noqa: F401 - the real lazy rule, scaled (autouse)
from tests.test_d28_taken_name import FILM, WORDS, _magnet_press, home  # noqa: F401 - home: the taken-name fixture
from tests.test_local_index import net  # noqa: F401 - the local-index fixture

DEAD = {"1080": (0.0, 0), "720": (3 * MB, 3), "2160": (3 * MB, 3)}  # the press's own copy gets nothing


def _dead_press(client, fake_qbit) -> tuple[str, dict]:  # noqa: F811
    releases = _releases(client)
    for r in releases:
        fake_qbit.speed[_hash(r)], fake_qbit.peers[_hash(r)] = DEAD[r["tier"]]
    own = _press(client, fake_qbit, releases[0])
    return own, releases[0]


def _again(client, release: dict) -> dict:
    res = client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})
    assert res.status_code == 201, res.text
    return res.json()


def _wait(client, own: str, seconds: float) -> None:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline:
        _ask(client, own)


def _woken(caplog) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == "race woken"]


def test_a_keep_then_a_join_of_the_same_copy_keeps_the_race_and_its_clock(net, fake_qbit, caplog) -> None:  # noqa: F811
    """The press's replay. Fails before: the keep orphaned the race, the join started none, no partner ever came."""
    caplog.set_level(logging.INFO, logger="app.race")
    client = net.client
    own, release = _dead_press(client, fake_qbit)
    pressed = time.monotonic()
    _wait(client, own, BYTES_AT / 3)
    assert client.post(f"/api/torrents/{own}/keep").status_code == 204  # the TV's card, OK again: Get & play's stop
    again = time.monotonic()
    assert _again(client, release)["joined"] is True  # ... and its start: the same copy, joined
    _wait(client, own, BYTES_AT + 1.0)
    woken = _woken(caplog)
    assert woken, "was: no wake; the press waited on its one dead copy"
    assert len(fake_qbit.added_links) == 3, "its two partners started"
    assert float(woken[0].after_s) >= BYTES_AT and woken[0].after_s < round(again - pressed, 1) + BYTES_AT, \
        "by the first press's clock, not the second's"
    assert [r for r in caplog.records if r.getMessage() == "race rejoined"], "logged"


def test_three_restarts_in_a_row_still_wake_at_the_first_press_s_time(net, fake_qbit, caplog) -> None:  # noqa: F811
    """#380 pressed four times, about 2.2 s apart. Fails before: only the first press had a race."""
    caplog.set_level(logging.INFO, logger="app.race")
    client = net.client
    own, release = _dead_press(client, fake_qbit)
    for n in range(3):
        _wait(client, own, BYTES_AT / 5)
        if n == 0:  # the first press added it, so its stop keeps it; the later ones joined it and let go of nothing
            assert client.post(f"/api/torrents/{own}/keep").status_code == 204
        assert _again(client, release)["info_hash"].lower() == own
    _wait(client, own, BYTES_AT)
    woken = _woken(caplog)
    assert woken and float(woken[0].after_s) < BYTES_AT + 1.0, "woke by the first press's clock"
    assert len(fake_qbit.added_links) == 3


def test_a_cancel_then_the_same_copy_added_again_takes_up_the_race(net, fake_qbit, caplog) -> None:  # noqa: F811
    """A copy with nothing yet is cancelled, not kept (the TV's and the web's letGo), so the repeat press adds it again.
    Fails before: a fresh race with a fresh clock, so a person pressing every 2 s never got a backup."""
    caplog.set_level(logging.INFO, logger="app.race")
    client = net.client
    own, release = _dead_press(client, fake_qbit)
    _wait(client, own, BYTES_AT / 3)
    assert client.post(f"/api/torrents/{own}/cancel").status_code == 204
    assert _again(client, release)["joined"] is False  # gone, so added again
    _wait(client, own, BYTES_AT + 1.0)
    rejoined = [r for r in caplog.records if r.getMessage() == "race rejoined"]
    assert rejoined and rejoined[0].fresh is True
    woken = _woken(caplog)
    assert woken and float(woken[0].after_s) < BYTES_AT + 1.0, "by the first press's clock"


def test_another_account_s_join_never_takes_up_a_s_race(net, fake_qbit, caplog) -> None:  # noqa: F811
    """Rule 9: B joining the copy A let go is B's own wait. A's race is not taken up by it."""
    caplog.set_level(logging.INFO, logger="app.race")
    a, b = _member(net, "member-a"), _member(net, "member-b")
    own, release = _dead_press(a, fake_qbit)
    _wait(a, own, BYTES_AT / 3)
    assert a.post(f"/api/torrents/{own}/keep").status_code == 204
    assert _again(b, release)["joined"] is True
    assert not [r for r in caplog.records if r.getMessage() == "race rejoined"]


def test_a_join_after_rejoin_seconds_is_an_ordinary_join(net, fake_qbit, caplog, monkeypatch) -> None:  # noqa: F811
    caplog.set_level(logging.INFO, logger="app.race")
    monkeypatch.setattr(race, "REJOIN_SECONDS", 0.2)
    client = net.client
    own, release = _dead_press(client, fake_qbit)
    _wait(client, own, BYTES_AT / 3)
    assert client.post(f"/api/torrents/{own}/keep").status_code == 204
    races = race._races(client.app.state.cs).values()
    assert wait_until(lambda: all(r.orphaned is not None and time.monotonic() - r.orphaned > race.REJOIN_SECONDS
                                  for r in races), 5.0)
    _again(client, release)
    assert not [r for r in caplog.records if r.getMessage() == "race rejoined"]


def test_a_race_whose_end_removed_its_partners_is_not_taken_up(net, fake_qbit, caplog) -> None:  # noqa: F811
    """Its partners were started and are gone with its end: a repeat press is a new wait, as before."""
    caplog.set_level(logging.INFO, logger="app.race")
    client = net.client
    own, release = _dead_press(client, fake_qbit)
    _wait(client, own, BYTES_AT + 1.0)
    assert _woken(caplog) and len(fake_qbit.added_links) == 3
    assert client.post(f"/api/torrents/{own}/keep").status_code == 204
    # ORPHAN_SECONDS (0.3 s here), then its end removes the partners
    assert wait_until(lambda: all(r.ended for r in race._races(client.app.state.cs).values()), 5.0)
    _again(client, release)
    assert not [r for r in caplog.records if r.getMessage() == "race rejoined"]


@pytest.mark.parametrize("who", ["admin", "member"])
def test_the_on_disk_409_says_its_reason_on_both_lines(home, fake_qbit, caplog, who) -> None:  # noqa: F811
    """Play moves on to its next copy on this 409; triage passes this one reason by. Fails before: no reason."""
    caplog.set_level(logging.INFO)
    r = _magnet_press(home[who], f"magnet:?xt=urn:btih:{'1' * 40}&dn={FILM}")
    assert (r.status_code, r.json().get("detail")) == (409, WORDS[who])
    steps = [x for x in caplog.records if x.getMessage() == "play add steps" and x.outcome == "409"]
    assert steps and steps[-1].reason == torrents.ON_DISK_REASON
    access = [x for x in caplog.records if x.getMessage() == "request" and getattr(x, "status", None) == 409]
    assert access and access[-1].refusal == torrents.ON_DISK_REASON


def test_another_409_says_no_such_reason(home, fake_qbit, caplog) -> None:  # noqa: F811
    """Guard: a 409 that isn't a planned move-on (here: a cancel of a download that isn't this account's) stays bare,
    so triage still counts it."""
    caplog.set_level(logging.INFO)
    r = home["member"].post(f"/api/torrents/{'9' * 40}/cancel")
    assert r.status_code == 409
    access = [x for x in caplog.records if x.getMessage() == "request" and getattr(x, "status", None) == 409]
    assert access and not hasattr(access[-1], "refusal")


# ---------------------------------------------------------------- the lead's measure of the on-disk refusals (a)


def _on_disk(monkeypatch, digest: str) -> None:
    """The copy ``digest``'s names land on something in the downloads folder (the local index's links name none)."""
    async def lands(_state, _uri: str, info_hash: str) -> bool:
        return info_hash.lower() == digest

    monkeypatch.setattr(torrents, "_magnet_lands_on_existing", lands)


def _post(client, release: dict):
    return client.post("/api/torrents/from-result", json={
        "provider": release["provider"], "magnet_url": release["magnet_url"], "title": release["title"],
        "attest_rights": True})


def _lines(caplog, message: str) -> list[logging.LogRecord]:
    return [r for r in caplog.records if r.getMessage() == message]


@pytest.mark.parametrize("before", [False, True])
def test_an_on_disk_refusal_and_the_copy_taken_instead_are_measured(net, fake_qbit, caplog, monkeypatch,  # noqa: F811
                                                                    before) -> None:
    """Per refusal: the same copy added here before (yes/no), its place in the play order, its quality and size class;
    then the copy the press took instead. No names. Fails before: no such lines."""
    caplog.set_level(logging.INFO, logger="app.routers.torrents")
    client = net.client
    releases = _releases(client)
    top = _hash(releases[0])
    if before:  # an earlier add of this very copy, since removed with its files kept
        with client.app.state.cs.db.connect() as conn:
            conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                         "VALUES(1, 'provider-magnet', 'm', ?, 'n', 'admin')", (top,))
    _on_disk(monkeypatch, top)
    assert _post(client, releases[0]).status_code == 409
    refused = _lines(caplog, "play refused on disk")
    assert len(refused) == 1 and refused[0].hash == top[:8] and refused[0].same_copy is before
    assert refused[0].rank == 0 and refused[0].tier == releases[0]["tier"] and refused[0].size == "1-3GB"
    assert _post(client, releases[1]).status_code == 201
    took = _lines(caplog, "play took instead")
    assert len(took) == 1
    t = took[0]
    assert (t.same_copy, t.refused_rank, t.refused_tier) == (before, 0, releases[0]["tier"])
    assert t.rank not in (None, 0) and t.tier == releases[1]["tier"] and t.size == "1-3GB" and t.joined is False
    assert not any(x in str(vars(r)) for r in [*refused, *took] for x in (releases[0]["title"], releases[1]["title"]))


def test_b_s_press_never_takes_a_s_on_disk_refusal(net, fake_qbit, caplog, monkeypatch) -> None:  # noqa: F811
    """Rule 9: A's refusal waits for A's next copy only."""
    caplog.set_level(logging.INFO, logger="app.routers.torrents")
    a, b = _member(net, "member-a"), _member(net, "member-b")
    releases = _releases(a)
    _releases(b)
    _on_disk(monkeypatch, _hash(releases[0]))
    assert _post(a, releases[0]).status_code == 409
    assert _post(b, releases[1]).status_code == 201
    assert not _lines(caplog, "play took instead"), "B's add never answers A's refusal"
    assert _post(a, releases[2]).status_code == 201
    assert len(_lines(caplog, "play took instead")) == 1


# ------------------------------------------------------------------ r1: the desk's six cases (#1285 r1)


def test_an_other_episode_of_the_same_pack_after_a_cancel_gets_its_own_backups(monkeypatch) -> None:
    """Blocker 1: episode 1 cancelled, then episode 2 added from the same season pack (one digest, another episode
    marker). Fails before: the repeat press took up episode 1's race and raced episode 1's backup."""
    from types import SimpleNamespace as NS

    from app.routers import entertainment
    from app.watch import mark_episode

    state = NS(settings=NS(race=True), releases=NS(_cache={}))
    monkeypatch.setattr(entertainment, "play_order", lambda found, anyway=False: found)
    monkeypatch.setattr(race, "_spawn", lambda coro, **kw: coro.close())
    digest = "a" * 40
    for ep in (1, 2):
        lead = {"magnet_url": mark_episode(f"magnet:?xt=urn:btih:{digest}", 1, ep), "tier": "1080",
                "title": "Season 1", "english": True, "provider": "sample"}
        backup = {**lead, "title": f"E{ep}", "seeders": 12, "magnet_url": f"magnet:?xt=urn:btih:{str(ep) * 40}"}
        state.releases._cache[("alice", "series", "show", 1, ep)] = NS(snapshot=lambda a=[lead, backup]: a)
        race.note_add(state, "alice", digest, lead)
        race.pressed(state, "alice", "series", "show", {digest})
        assert race._races(state)[digest].chosen[0]["title"] == f"E{ep}", "this episode's backup"
        race.let_go(state, "alice", digest, back=True)


def test_a_keep_still_running_when_the_join_answers_leaves_the_race_awake(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Blocker 2a: the keep holds at its ownership check while the repeat press's join finishes, then lets go. Fails
    before: the keep orphaned the race after the join took it up, so it never woke."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from tests.test_d27_race import install_race_clock

    fake_qbit.list_delay = 0
    client = net.client
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, release = _dead_press(client, fake_qbit)
    _ask(client, own)
    r = race._races(client.app.state.cs)[own]
    entered, go = threading.Event(), threading.Event()
    checked = torrents._others_took_part

    def held(*args, **kwargs):
        entered.set()
        assert go.wait(5)
        return checked(*args, **kwargs)

    monkeypatch.setattr(torrents, "_others_took_part", held)
    with ThreadPoolExecutor() as pool:
        keep = pool.submit(client.post, f"/api/torrents/{own}/keep")
        try:
            assert entered.wait(5)
            assert _again(client, release)["joined"]
        finally:
            go.set()
        assert keep.result().status_code == 204
    clock.advance(2)
    _ask(client, own)
    assert r.orphaned is None and r.woke is not None, "the repeat press's race, awake by the first press's clock"


def test_a_keep_before_the_first_ask_then_a_join_still_races(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Blocker 2b: the page lets go before its first Play ask, then the same person joins the same copy. Fails
    before: the keep dropped the pending press and the join raced nothing (zero races)."""
    from tests.test_d27_race import install_race_clock

    fake_qbit.list_delay = 0
    client = net.client
    state = client.app.state.cs
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, release = _dead_press(client, fake_qbit)
    assert own in race._pending(state)
    state.qbit._read_cache.clear()
    assert client.post(f"/api/torrents/{own}/keep").status_code == 204
    assert _again(client, release)["joined"]
    clock.advance(2)
    _ask(client, own)
    assert own in race._races(state), "the join's first ask starts the press's race"


def test_b_s_press_never_takes_up_a_s_let_go_add(monkeypatch) -> None:
    """Rule 9: A's add let go before its first ask waits for A's repeat press of that row only."""
    from types import SimpleNamespace as NS

    state = NS(settings=NS(race=True))
    row = {"title": "a row", "provider": "p", "torrent_url": None, "magnet_url": "magnet:?xt=urn:btih:" + "d" * 40}
    digest = "d" * 40
    race.note_add(state, "member-a", digest, dict(row))
    race.let_go(state, "member-a", digest, back=True)
    assert digest not in race._pending(state) and digest in race._let_go_adds(state)
    assert not race.rejoin(state, "member-b", digest, entry=dict(row)), "another account's press"
    assert not race.rejoin(state, "member-a", digest, entry={**row, "title": "another row"}), "another row"
    assert digest in race._let_go_adds(state)
    assert race.rejoin(state, "member-a", digest, entry=dict(row))
    assert race._pending(state)[digest]["account"] == "member-a" and digest not in race._let_go_adds(state)


def test_a_keep_during_the_first_partner_add_retries_on_the_rejoin(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Blocker 3: the keep lands while the wake's partner add is out; cleanup removes it, then the person rejoins.
    Fails before: the race stayed woke and filled with zero partners and never added another."""
    import asyncio
    import threading

    from tests.test_d27_race import install_race_clock

    fake_qbit.list_delay = 0
    client = net.client
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, release = _dead_press(client, fake_qbit)
    _ask(client, own)
    r = race._races(client.app.state.cs)[own]
    entered, go, finished = threading.Event(), threading.Event(), threading.Event()
    add, start = torrents.add_result, race._start

    async def held(*args, **kwargs):
        if not kwargs.get("top"):
            entered.set()
            assert await asyncio.to_thread(go.wait, 5)
        return await add(*args, **kwargs)

    async def started(*args):
        try:
            return await start(*args)
        finally:
            finished.set()

    monkeypatch.setattr(torrents, "add_result", held)
    monkeypatch.setattr(race, "_start", started)
    clock.advance(2)
    _ask(client, own)
    try:
        assert entered.wait(5)
        assert client.post(f"/api/torrents/{own}/keep").status_code == 204
    finally:
        go.set()
    assert finished.wait(5)
    assert _again(client, release)["joined"]
    clock.advance(2)
    for _ in range(5):
        _ask(client, own)
    assert any(c.partner for c in r.copies.values()), "the rejoined race adds its partners again"


def test_two_overlapping_first_presses_make_one_add_and_one_race(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """Blocker 4 (older than #1285, the case #380 promises): both presses pass the joined check before either adds.
    Fails before: two adds and two live races for one copy."""
    import asyncio
    import threading
    from concurrent.futures import ThreadPoolExecutor

    fake_qbit.list_delay = 0
    client = net.client
    state = client.app.state.cs
    release = _releases(client)[0]
    own = _hash(release)
    first, second, go = threading.Event(), threading.Event(), threading.Event()
    present = torrents._present

    async def held(*args):
        outcome = await present(*args)
        if not first.is_set():
            first.set()
            assert await asyncio.to_thread(second.wait, 5)
        elif not second.is_set():
            second.set()
            assert await asyncio.to_thread(go.wait, 5)
        return outcome

    monkeypatch.setattr(torrents, "_present", held)
    with ThreadPoolExecutor() as pool:
        one = pool.submit(_again, client, release)
        assert first.wait(5)
        two = pool.submit(_again, client, release)
        try:
            a = one.result(timeout=5)
            _ask(client, own)
            old = race._races(state)[own]
        finally:
            go.set()
        b = two.result(timeout=5)
    _ask(client, own)
    assert (a["joined"], b["joined"]) == (False, True), "the second press joins the first one's add"
    assert len(fake_qbit.added_links) == 1
    assert race._races(state)[own] is old and not old.task.done()


def test_the_copy_taken_instead_keeps_no_download_id(net, fake_qbit, caplog, monkeypatch) -> None:  # noqa: F811
    """Blocker 5: the persisted log drops a refusal's ``hash``; the line after it must not carry the same id. Fails
    before: "play took instead" kept it under ``refused``."""
    import json

    from app.logging_setup import PersistedFormatter

    caplog.set_level(logging.INFO)
    client = net.client
    releases = _releases(client)
    top = _hash(releases[0])
    _on_disk(monkeypatch, top)
    assert _post(client, releases[0]).status_code == 409
    assert _post(client, releases[1]).status_code == 201
    took = [json.loads(PersistedFormatter().format(r)) for r in _lines(caplog, "play took instead")]
    assert took and top[:8] not in json.dumps(took)


# ------------------------------------------------------------------ round 2 (the desk's review of a66733fb9)


def test_a_keep_held_over_the_first_ask_never_orphans_the_newer_press(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """r2 blocker 2: the keep holds at its ownership check, the same copy is joined (rejoin marks the pending add),
    the first Play ask builds the race, then the keep lets go. Fails before: the race was built without the join's
    mark, so the older keep orphaned the newer press."""
    import threading
    from concurrent.futures import ThreadPoolExecutor

    from tests.test_d27_race import install_race_clock

    fake_qbit.list_delay = 0
    client = net.client
    state = client.app.state.cs
    install_race_clock(monkeypatch, fake_qbit)
    own, release = _dead_press(client, fake_qbit)
    assert own in race._pending(state), "no ask yet"
    entered, go = threading.Event(), threading.Event()
    checked = torrents._others_took_part

    def held(*args, **kwargs):
        entered.set()
        assert go.wait(5)
        return checked(*args, **kwargs)

    monkeypatch.setattr(torrents, "_others_took_part", held)
    with ThreadPoolExecutor() as pool:
        keep = pool.submit(client.post, f"/api/torrents/{own}/keep")
        try:
            assert entered.wait(5)
            assert _again(client, release)["joined"]
            _ask(client, own)
            assert own in race._races(state), "the first ask's race"
        finally:
            go.set()
        assert keep.result().status_code == 204
    assert race._races(state)[own].orphaned is None, "the newer press's race, not let go"


def test_a_rejoin_while_the_partner_s_removal_is_out_wakes_again(net, fake_qbit, monkeypatch) -> None:  # noqa: F811
    """r2 blocker 3: the keep lands while the wake's one partner add is out; that add's removal (``_remove``) waits
    for its torrent list while the person rejoins. Fails before: the rejoin saw ``filled`` False and left the wake,
    then the start ended filled with no partner and five asks added none."""
    import asyncio
    import threading

    from tests.test_d27_race import install_race_clock

    fake_qbit.list_delay = 0
    client = net.client
    state = client.app.state.cs
    clock = install_race_clock(monkeypatch, fake_qbit)
    own, release = _dead_press(client, fake_qbit)
    _ask(client, own)
    r = race._races(state)[own]
    r.chosen = r.chosen[:1]  # one backup
    entered, go, finished = threading.Event(), threading.Event(), threading.Event()
    listing, listed = threading.Event(), threading.Event()
    add, start, remove = torrents.add_result, race._start, race._remove
    armed = {"on": False}

    async def held(*args, **kwargs):
        if not kwargs.get("top"):
            entered.set()
            assert await asyncio.to_thread(go.wait, 5)
        return await add(*args, **kwargs)

    async def started(*args):
        try:
            return await start(*args)
        finally:
            finished.set()

    real = state.qbit.torrents

    async def torrents_list(*args, **kwargs):
        if armed["on"]:
            armed["on"] = False
            listing.set()
            assert await asyncio.to_thread(listed.wait, 5)
        return await real(*args, **kwargs)

    async def removing(*args):
        armed["on"] = True  # its torrent list is the next one
        return await remove(*args)

    monkeypatch.setattr(torrents, "add_result", held)
    monkeypatch.setattr(race, "_start", started)
    monkeypatch.setattr(race, "_remove", removing)
    monkeypatch.setattr(state.qbit, "torrents", torrents_list)
    clock.advance(2)
    _ask(client, own)
    try:
        assert entered.wait(5)
        assert client.post(f"/api/torrents/{own}/keep").status_code == 204
        go.set()
        assert listing.wait(5), "the partner's removal waits for its list"
        assert not r.filled and not any(c.partner for c in r.copies.values())
        assert _again(client, release)["joined"]
    finally:
        go.set()
        listed.set()
    assert finished.wait(5)
    clock.advance(2)
    for _ in range(5):
        _ask(client, own)
    assert any(c.partner for c in r.copies.values()), "the rejoined race adds its backup again"
