"""Day 30, Riptide round 4 (docs/GET-AND-PLAY.md "Day 30: Riptide round 4"). The round-3 re-measure on production
(getplay-d12528f, 35 presses: films 14.5 s, pack episodes 23.7 s) and the night's triage found:

1. pack episodes kept a lead that must be converted over a copy that plays as it is with 12-13 seeders: the ``direct``
   swap asked for as many seeders as the lead, up to 20;
2. a lead both weak and converted (3064: 2.39 GB, 6 seeders) stayed over a far healthier as-is copy that is heavy
   (7.75 GB, 57 seeders, 8.1 Mbit/s);
3. a catalog runtime of "1 min" made every copy of a series heavy and turned the swaps off;
4. an episode no copy has (S1 E0): the select step paused a pack and nothing resumed it when an ask found its file
   there; the kept copies of that press were joined by the same press and so never swept;
5. a press a race partner won was logged "unfinished" 600 s later (4 of 35 presses)."""

from __future__ import annotations

import asyncio
import logging
import time
from typing import Any

from app import race, watch
from app.releases import group, runtime_minutes
from app.routers import torrents
from tests.test_gp_stuck import _fresh, _kept_copy
from tests.test_watch_member_view import THEIRS, family  # noqa: F401 - fixture

GB = 2**30


def _rel(name: str, tier: str, gb: float, seeders: int, compat: str = "likely", kind: str = "movie",
         **extra: Any) -> dict[str, Any]:
    res = {"2160": 2160, "1080": 1080, "720": 720}.get(tier, 480)
    return {"title": name, "tier": tier, "size_bytes": int(gb * GB), "seeders": seeders, "languages": [],
            "english": True, "kind": kind, "compat": {"level": compat}, "quality": {"resolution": res},
            "confidence": {"level": "id", "year_differs": False}, **extra}


def _rec(choices: list[dict[str, Any]]) -> dict[str, Any]:
    return next(c for c in choices if c.get("recommended"))


# ------------------------------------------------------------------ 1. the converted episode lead


def test_a_converted_episode_lead_gives_way_to_a_direct_copy_with_10_or_more_seeders() -> None:
    """getplay-d12528f's three converted pack-episode leads that stayed (``lead_why: tier``): each had a copy that plays
    as it is with 12-13 seeders. Before, ``direct`` needed as many as the lead up to 20. Fails before."""
    for lead, direct, runtime in ((("4947", "1080", 1.46, 21), ("4947 720p", "720", 0.44, 12), "57 min"),
                                  (("3792", "1080", 0.77, 16), ("3792 720p", "720", 0.26, 12), "51 min"),
                                  (("8384", "1080", 0.21, 19), ("8384 1080p", "1080", 0.72, 13), "40 min")):
        choices = group([_rel(*lead, "external", "episode"), _rel(*direct, "likely", "episode")], runtime=runtime)
        assert (_rec(choices)["release"]["title"], _rec(choices)["why"]) == (direct[0], "direct"), lead[0]


def test_guard_a_direct_copy_must_be_well_shared_itself() -> None:
    """Guard: 9 seeders is weak (WEAK_SEEDERS 10), and a lead with fewer still asks for as many as it has."""
    lead = _rel("a", "1080", 1.46, 21, "external", "episode")
    assert _rec(group([lead, _rel("b", "720", 0.44, 9, kind="episode")], runtime="57 min"))["release"]["title"] == "a"
    small = _rel("a", "1080", 1.46, 8, "external", "episode")  # weak + converted: 8 needed at most, and 10 itself
    assert _rec(group([small, _rel("b", "720", 0.44, 9, kind="episode")], runtime="57 min"))["release"]["title"] == "a"


# ------------------------------------------------------------------ 2. the weak and converted lead


def test_a_weak_converted_lead_gives_way_to_a_heavy_far_healthier_copy_that_plays_as_it_is() -> None:
    """3064 (getplay-d12528f press 25, 32.2 s): 2.39 GB, 6 seeders, converted, over 7.75 GB, 57 seeders, plays as it
    is (8.1 Mbit/s over 137 min: heavy). The lead: such a copy must be able to replace a lead both weak and converted.
    Fails before."""
    choices = group([_rel("a", "1080", 2.39, 6, "external"), _rel("b", "1080", 7.75, 57),
                     _rel("c", "1080", 63.0, 10), _rel("d", "1080", 68.08, 31)], runtime="137 min")
    rec = _rec(choices)
    assert (rec["release"]["title"], rec["why"], rec["slow"]) == ("b", "healthier+direct", "weak+converted")
    assert rec["mbps"] == round(7.75 * GB * 8 / (137 * 60) / 1e6, 2) > 4.5, "the stages line shows the pick is heavy"


def test_guard_the_heavy_allowance_needs_a_lead_both_weak_and_converted_and_stays_bounded() -> None:
    """Guard: only for a lead both weak and converted, only a copy that plays as it is and is far healthier, and never
    above WEAK_CONVERTED_MBPS (9 Mbit/s: a 63 GB copy is out)."""
    heavy = _rel("b", "1080", 7.75, 57)
    assert _rec(group([_rel("a", "1080", 2.39, 6), heavy], runtime="137 min"))["release"]["title"] == "a"  # weak only
    assert _rec(group([_rel("a", "1080", 2.39, 30, "external"), heavy], runtime="137 min"))["release"]["title"] == "a"
    assert _rec(group([_rel("a", "1080", 2.39, 6, "external"), _rel("b", "1080", 63.0, 57)],
                      runtime="137 min"))["release"]["title"] == "a"
    assert _rec(group([_rel("a", "1080", 2.39, 6, "external"), _rel("b", "1080", 7.75, 20)],  # not 5x
                      runtime="137 min"))["release"]["title"] == "a"


# ------------------------------------------------------------------ 3. an implausible catalog runtime


def test_an_implausible_catalog_runtime_is_set_aside() -> None:
    """BUG-runtime-1min.md: a series read "1 min", so its 0.77 GB episode rated 110 Mbit/s and no swap could happen.
    Its repro now recommends the copy that plays as it is, and the choice says the runtime was set aside. Fails
    before."""
    assert runtime_minutes("1 min", "episode") is None and runtime_minutes("1 min") == 1
    assert runtime_minutes("5 min", "movie") is None and runtime_minutes("700 min", "movie") is None
    rs = [_rel("A converted 1080p", "1080", 1.0, 30, "external", "episode"),
          _rel("B direct 720p", "720", 0.5, 120, "likely", "episode")]
    for runtime in ("44 min", "1 min"):
        rec = _rec(group([dict(r) for r in rs], runtime=runtime))
        assert (rec["release"]["title"], rec["why"]) == ("B direct 720p", "direct"), runtime
    assert _rec(group([dict(r) for r in rs], runtime="1 min")).get("runtime_ignored") is True


def test_guard_a_real_short_runtime_still_counts() -> None:
    """Guard: a 22-minute sitcom and a 12-minute short keep their runtimes (PLAUSIBLE_MINUTES)."""
    assert runtime_minutes("22 min", "episode") == 22 and runtime_minutes("12 min", "movie") == 12
    rec = _rec(group([_rel("a", "1080", 0.5, 30, kind="episode")], runtime="22 min"))
    assert rec["mbps"] == round(0.5 * GB * 8 / (22 * 60) / 1e6, 2) and "runtime_ignored" not in rec


# ------------------------------------------------------------------ the stages line


class _Search:
    def __init__(self, found: dict[str, Any]) -> None:
        self.found = found

    def snapshot(self) -> dict[str, Any]:
        return self.found


class _State:
    def __init__(self, found: dict[str, Any] | None = None) -> None:
        class Finder:
            def __init__(self) -> None:
                self._inflight: dict[Any, Any] = {}
                self._cache = {("a", "series", "tt1", 1, 1): _Search(found or {})}

        self.releases = Finder()


def test_the_stages_line_shows_the_lead_s_bitrate_and_an_ignored_runtime() -> None:
    """``lead_mbps`` and ``runtime_ignored`` on the press's stages line. Fails before."""
    magnet = "magnet:?xt=urn:btih:" + "cd" * 20
    found = {"choices": group([_rel("a", "1080", 1.0, 30, "external", "episode"),
                               _rel("b", "720", 0.5, 120, "likely", "episode", provider="p", magnet_url=magnet)],
                              runtime="1 min")}
    state = _State(found)
    watch.note_play_add(state, "cd" * 20)
    watch.note_play_candidates(state, "a", "cd" * 20, {"provider": "p", "title": "b", "torrent_url": None,
                                                       "magnet_url": magnet})
    entry = watch._play_stages(state)["cd" * 20]
    assert entry.get("runtime_ignored") is True and entry.get("lead_mbps") == round(0.5 * GB * 8 / (49 * 60) / 1e6, 2)


# ------------------------------------------------------------------ 5. a press a partner won


def test_a_press_a_race_partner_won_is_logged_ready_at_the_decision(caplog) -> None:
    """Production (getplay-d12528f): 4 of 35 presses whose race a partner won were logged "unfinished" 600 s later,
    though the press played at the decision. ``race._decide`` now logs the press's line "ready" with ``won_by``.
    Fails before (no line at the decision)."""
    caplog.set_level(logging.INFO, logger="app.watch")
    own, partner = "ab" * 20, "ef" * 20

    class State:
        settings = None

    state = State()
    watch.note_play_add(state, own)
    entry = watch._play_stages(state)[own]
    entry["asked_s"], entry["details_s"] = 20.0, 2.1
    rc = race.Race(account="a", kind="series", identity="tt1", handle=own)
    rc.copies = {own: race.Copy(own, partner=False), partner: race.Copy(partner, partner=True, ready_at=time.monotonic(),
                                                                         peers=3)}
    race._decide(state, rc, partner, time.monotonic())
    [line] = [r for r in caplog.records if r.getMessage() == "get and play stages"]
    assert (line.outcome, line.won_by, line.details_s) == ("ready", partner[:8], 2.1)
    assert own not in watch._play_stages(state), "logged once"


def test_guard_a_press_its_own_copy_won_is_left_to_its_own_answer(caplog) -> None:
    """Guard: when the press's own copy wins, its line comes from the availability answer, as before."""
    caplog.set_level(logging.INFO, logger="app.watch")
    own = "ab" * 20

    class State:
        settings = None

    state = State()
    watch.note_play_add(state, own)
    rc = race.Race(account="a", kind="movie", identity="tt1", handle=own)
    rc.copies = {own: race.Copy(own, partner=False, ready_at=time.monotonic(), peers=3)}
    race._decide(state, rc, own, time.monotonic())
    assert not [r for r in caplog.records if r.getMessage() == "get and play stages"]
    assert own in watch._play_stages(state)


# ------------------------------------------------------------------ 4. an episode no copy has


class _PackQbit:
    """qBittorrent's calls the select step makes (the real signatures), on one season pack of E01-E02."""

    def __init__(self) -> None:
        self.calls: list[tuple[str, Any]] = []
        self.list = [{"index": 0, "name": "Show.S01E01.720p.mkv", "size": 400 << 20, "priority": 1, "progress": 0},
                     {"index": 1, "name": "Show.S01E02.720p.mkv", "size": 400 << 20, "priority": 1, "progress": 0}]

    async def files(self, info_hash: str) -> list[dict[str, Any]]:
        return [dict(f) for f in self.list]

    async def set_file_priority(self, info_hash: str, file_ids: list[int], priority: int) -> None:
        if file_ids:
            self.calls.append(("priority", (tuple(file_ids), priority)))

    async def pause(self, hashes: list[str]) -> None:
        self.calls.append(("pause", tuple(hashes)))

    async def resume(self, hashes: list[str]) -> None:
        self.calls.append(("resume", tuple(hashes)))

    async def torrents(self, category: str | None = None) -> list[dict[str, Any]]:
        return []

    async def toggle_first_last_piece_prio(self, hashes: list[str]) -> None:
        self.calls.append(("first-last", tuple(hashes)))


def test_a_pack_paused_for_an_episode_it_lacks_resumes_when_an_ask_finds_its_file() -> None:
    """Production 12-03 00:50-00:51: S1 E0's press paused the pack (it has no E0), and the next press, for an episode
    it has, set that file's priority but left the pack paused: nothing downloaded. Fails before (no resume)."""
    class State:
        qbit = _PackQbit()

    state = State()
    raw = {"hash": "7a" * 20, "added_on": 1.0, "f_l_piece_prio": True}
    missing = watch.PackPick(season=1, episodes=[0], latest={"a": 0}, created=True, whole=False, asked=frozenset({0}))
    assert asyncio.run(watch.select_pack_files(state, raw, missing)) == {0: None}
    assert ("pause", ("7a" * 20,)) in state.qbit.calls
    state.qbit.calls.clear()
    second = watch.PackPick(season=1, episodes=[0, 2], latest={"a": 2}, created=True, whole=False,
                            asked=frozenset({0, 2}))
    found = asyncio.run(watch.select_pack_files(state, raw, second))
    assert found is not None and found[2] is not None
    assert ("resume", ("7a" * 20,)) in state.qbit.calls


def test_guard_a_pack_paused_by_someone_else_is_never_resumed_by_the_select_step() -> None:
    """Guard: only a pause the select step made itself is lifted (a Downloads pause stays)."""
    class State:
        qbit = _PackQbit()

    state = State()
    raw = {"hash": "7b" * 20, "added_on": 1.0, "f_l_piece_prio": True, "state": "stoppedDL"}
    pick = watch.PackPick(season=1, episodes=[2], latest={"a": 2}, created=True, whole=False, asked=frozenset({2}))
    asyncio.run(watch.select_pack_files(state, raw, pick))
    assert not [c for c in state.qbit.calls if c[0] == "resume"]


def test_a_kept_copy_its_own_press_joined_again_is_still_swept(authed, family, fake_qbit) -> None:  # noqa: F811
    """Production: three paused packs the S1 E0 press kept were joined by the same press 8 s later, and so counted as
    nobody's kept copy: they stayed 10 h. The keeper's own join no longer makes it so; another account's still does
    (test_gp_stuck). Fails before."""
    state = authed.app.state.cs
    at = _kept_copy(authed, fake_qbit, ago=torrents.KEEP_SECONDS + 60)
    with state.db.connect() as conn:
        conn.execute("INSERT INTO submissions(created_at, kind, source, info_hash, name, username) "
                     "VALUES(?, 'joined', 'x', ?, 'Film', 'admin')", (at + 8, THEIRS))
    _fresh(authed)
    assert asyncio.run(watch.sweep_kept(state)) == [THEIRS]
