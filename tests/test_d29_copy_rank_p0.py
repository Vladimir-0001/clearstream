"""Day 29 P0, the copy-rank fix team (docs/GET-AND-PLAY.md "Day 29 P0: one copy-rank rule" and "Day 29 P0: the warm
that took the press's copy"). The real-download re-measure on production (getplay-427ca0b, 40 presses) found:

1. the weak-lead rule (``_far_healthier``'s 5x arm) had no bound on conversion or bitrate: a 1.85 GB 1080p with 7
   seeders gave way to a 45.86 GB, 48 Mbit/s remux that must be converted, over a 1.86 GB copy with 26;
2. pack episodes led with a 1080p that must be converted over a 720p that plays as it is, better shared;
3. greedy's warm, its link resolved outside the lock, could land between the press's ``claim`` and its own add, and
   take the copy the press was adding (a press dead, a first copy lost).

The copy rank is now one rule (``releases._lead``), and the press's stages line says why its lead won."""

from __future__ import annotations

import asyncio
from typing import Any

from app import greedy, watch
from app.releases import group
from tests.engine_double import OpeningDouble
from tests.helpers import wait_until
from tests.test_d27_greedy import PLAY, URL, GreedyQbit, _press, _top, fake_qbit, film  # noqa: F401
from tests.test_d28_greedy_engine import _layer, make_client, opening  # noqa: F401

GB = 2**30


def _rel(name: str, tier: str, gb: float, seeders: int, compat: str = "likely", **extra: Any) -> dict[str, Any]:
    res = {"2160": 2160, "1080": 1080, "720": 720}.get(tier, 480)
    return {"title": name, "tier": tier, "size_bytes": int(gb * GB), "seeders": seeders, "languages": [],
            "english": True, "kind": "movie", "compat": {"level": compat}, "quality": {"resolution": res},
            "confidence": {"level": "id", "year_differs": False}, **extra}


def _recommended(choices: list[dict[str, Any]]) -> dict[str, Any]:
    return next(c for c in choices if c.get("recommended"))


def _title(choices: list[dict[str, Any]]) -> str:
    return str(_recommended(choices)["release"]["title"])


# ------------------------------------------------------------------ 1. the weak lead and the remux


def test_a_weak_lead_never_gives_way_to_a_converted_heavy_remux() -> None:
    """BUG-healthier-picks-remux.md, its repro: on 3623bf1 the 45.86 GB remux (36 seeders, 48 Mbit/s over 136 min,
    converted) is Recommended, play rank 0, because 36 >= 5 x 7 and the 5x arm weighed nothing else. Now a copy that
    starts slower in any way never replaces the lead, and the 1.86 GB copy with 26 seeders leads: the lead's own tier,
    about its size, 3 times its seeders."""
    remux = _rel("c remux", "1080", 45.86, 36, "external", quality={"resolution": 1080, "source": "remux"})
    choices = group([_rel("a", "1080", 1.85, 7), _rel("b", "1080", 1.86, 26), remux], runtime="136 min")
    assert _title(choices) == "b"
    assert _recommended(choices)["why"] == "healthier" and _recommended(choices)["slow"] == "weak"
    # Without the 26-seeder copy the weak lead stays: the remux is no faster start, however well shared.
    assert _title(group([_rel("a", "1080", 1.85, 7), remux], runtime="136 min")) == "a"
    # Nor a heavy copy that plays as it is (6 GB over 90 min is 9.5 Mbit/s).
    assert _title(group([_rel("a", "1080", 1.85, 7), _rel("big", "1080", 6, 80)], runtime="90 min")) == "a"


def test_guard_the_day_27_weak_lead_swaps_still_happen() -> None:
    """Guard (passes before): the measured day-27 case (a 5-7-seeder 1080p, a 72-143-seeder copy of similar size that
    started in 22-24 s) and the day-29 lighter copy still lead."""
    assert _title(group([_rel("a 1080p", "1080", 2, 7), _rel("b 720p", "720", 1.5, 143)])) == "b 720p"
    assert _title(group([_rel("a 1080p", "1080", 1.6, 6), _rel("b 1080p", "1080", 2.4, 72)])) == "b 1080p"
    assert _title(group([_rel("a 1080p", "1080", 2.01, 6), _rel("b 720p", "720", 0.83, 25)])) == "b 720p"


def test_guard_a_same_tier_copy_needs_about_the_lead_s_size_and_3x_its_seeders() -> None:
    """Guard: the same-size arm reaches no further than 10 % bigger, 3x and 20 seeders, in the lead's own tier."""
    lead = _rel("a", "1080", 1.85, 7)
    assert _title(group([lead, _rel("b", "1080", 2.2, 26)], runtime="136 min")) == "a"  # 19 % bigger
    assert _title(group([lead, _rel("b", "1080", 1.86, 20)], runtime="136 min")) == "a"  # under 3x
    assert _title(group([_rel("a", "1080", 2, 5), _rel("b 720p", "720", 1.5, 24)])) == "a"  # another tier: 60 %


# ------------------------------------------------------------------ 2. conversion in the lead choice


def _episode(name: str, tier: str, gb: float, seeders: int, compat: str) -> dict[str, Any]:
    return _rel(name, tier, gb, seeders, compat, kind="episode")


def test_a_converted_lead_gives_way_to_a_healthy_copy_that_plays_as_it_is() -> None:
    """REPORT.md's pack episodes (window C, 41d1cfc): each led with a 1080p that must be converted over a 720p that
    plays as it is with more seeders; 3623bf1 recommends the 1080p in all three. Fast start first: the 720p leads."""
    for lead, direct in ((("6946 1080p", "1080", 1.25, 111), ("6946 720p", "720", 0.57, 146)),
                         (("1332 1080p", "1080", 0.90, 10), ("1332 720p", "720", 0.32, 74)),
                         (("3747 1080p", "1080", 0.40, 101), ("3747 720p", "720", 0.37, 117))):
        choices = group([_episode(*lead, "external"), _episode(*direct, "likely")], runtime="44 min")
        assert _title(choices) == direct[0]
        assert _recommended(choices)["why"] == "direct" and _recommended(choices)["slow"] == "converted"
    # A direct copy of the lead's own tier beats a better-shared 720p: past 20 seeders, quality decides.
    choices = group([_episode("a", "1080", 1.25, 111, "external"), _episode("b", "1080", 1.3, 40, "likely"),
                     _episode("c", "720", 0.57, 146, "likely")], runtime="44 min")
    assert _title(choices) == "b"


def test_guard_a_converted_lead_keeps_its_place_without_a_healthy_direct_copy() -> None:
    """Guard: the direct copy must be well shared itself (10), HD, its tier or one below, and neither heavy nor a
    fake-small file. (Day 30: "as shared as the lead" asks for 10 at most, no longer 20, so a 15-seeder copy now
    qualifies: tests/test_d30_riptide_r4.py.)"""
    lead = _episode("a", "1080", 1.25, 111, "external")
    for other in (_episode("b", "720", 0.57, 9, "likely"),  # weak
                  _episode("b", "sd", 0.30, 300, "likely"),  # SD is no good quality
                  _episode("b", "unknown", 0.30, 300, "likely"),
                  _episode("b", "720", 2.5, 300, "likely"),  # 7.6 Mbit/s over 44 min: heavy
                  _episode("b", "720", 0.1, 300, "likely")):  # 0.3 Mbit/s: a fake or a cut rip
        assert _title(group([lead, other], runtime="44 min")) == "a", other


def test_a_copy_of_unknown_bitrate_never_replaces_a_converted_lead() -> None:
    """The desk's review (round 3): a copy with no size, or a pack (``bitrate`` None), skipped the heavy cap and the
    0.6 Mbit/s floor, and ``direct`` let it replace a converted lead: nothing said it wasn't a 40 GB file or a fake.
    Fails before (``b``)."""
    lead = _episode("a", "1080", 1.25, 111, "external")
    no_size = {**_episode("b", "720", 0.57, 146, "likely"), "size_bytes": None}
    assert _title(group([lead, no_size], runtime="44 min")) == "a"
    multi = [_rel("a", "1080", 1.25, 111, "external", kind="multi"), _rel("b", "720", 9, 146, kind="multi")]
    assert _title(group(multi, runtime="44 min")) == "a"
    # A weak lead may still give way to a far healthier copy of unknown bitrate, as on day 27.
    assert _title(group([_rel("a", "1080", 2, 6), {**_rel("b", "1080", 2, 60), "size_bytes": None}])) == "b"


def test_exactly_10_seeders_is_not_weak() -> None:
    """Decision (GET-AND-PLAY.md): films whose first copy had 10-19 seeders were ready in a median 30.2 s, as with 20+;
    5-9 took 50.1 s. So 10 stays well shared, and the 10-seeder converted episode (1332) moves for its conversion."""
    choices = group([_rel("a", "1080", 2, 10), _rel("b", "720", 0.5, 29)])
    assert _title(choices) == "a" and _recommended(choices)["why"] == "tier" and "slow" not in _recommended(choices)
    choices = group([_rel("a", "1080", 2, 9), _rel("b", "720", 0.5, 29)])
    assert _title(choices) == "b" and _recommended(choices)["slow"] == "weak"


# ------------------------------------------------------------------ round 2: the runtime's hours


def test_a_runtime_with_hours_is_read_whole() -> None:
    """Round 2 (the lead): ``bitrate`` read only the runtime's first number, so "1h 50min" was 1 minute. Fails before
    (no ``runtime_minutes``; ``bitrate`` gave 110x the rate). Production's own form, and its "16S min" quirk, read
    as before."""
    from app.releases import bitrate, runtime_minutes

    for text, minutes in (("154 min", 154), ("16S min", 16), ("110", 110), ("1h 50min", 110), ("1h50m", 110),
                          ("1 hr 50 mins", 110), ("2h", 120), ("2 hours", 120), ("1.5h", 90), ("1:50", 110),
                          ("1:50:00", 110), ("PT1H50M", 110), ("PT110M", 110), ("PT2H", 120), ("pt1h50m30s", 110),
                          ("1h 50min 30s", 110), ("", None), ("unknown", None), ("0 min", None),
                          # the desk's NITs (round 3): unmarked minutes after the hours; only the first of two
                          ("1h50", 110), ("1 h 5", 65), ("90 min / 1h 30min", 90), ("100 min, 110 min", 100)):
        assert runtime_minutes(text) == minutes, text
    copy = _rel("a", "1080", 2, 30)
    assert bitrate(copy, "1h 50min") == bitrate(copy, "110 min")
    assert bitrate(copy, "") == bitrate(copy, "103 min"), "unknown: the films' median, as before"


def test_an_hours_runtime_never_turns_the_lead_choice() -> None:
    """Through ``_lead``, two picks the misread turned (fails before): read as 2 minutes, every copy is "heavy", so the
    remux case's healthy 1.86 GB copy and the 17 GB lead's light 720p were both refused, and the slow lead stayed."""
    remux = _rel("c remux", "1080", 45.86, 36, "external", quality={"resolution": 1080, "source": "remux"})
    for runtime in ("136 min", "2h 16min", "PT2H16M", "2:16"):
        choices = group([_rel("a", "1080", 1.85, 7), _rel("b", "1080", 1.86, 26), remux], runtime=runtime)
        assert (_title(choices), _recommended(choices)["slow"]) == ("b", "weak"), runtime
        choices = group([_rel("heavy", "1080", 17.03, 9), _rel("light 720p", "720", 1.4, 12)], runtime=runtime)
        assert _title(choices) == "light 720p" and _recommended(choices)["why"] == "lighter", runtime


# ------------------------------------------------------------------ why the lead won, on the stages line


class _Search:
    def __init__(self, found: dict[str, Any]) -> None:
        self.found = found

    def snapshot(self) -> dict[str, Any]:
        return self.found


def test_the_stages_line_says_why_the_lead_won() -> None:
    """The re-measure team couldn't explain re-rankings afterwards: the stages line now carries ``lead_why`` (the tier
    lead, or the swap's gains) and ``lead_slow`` (what made the tier lead slow). Fails before (no such fields)."""
    magnet = "magnet:?xt=urn:btih:" + "cd" * 20
    found = {"choices": group([_episode("a", "1080", 1.25, 111, "external"),
                               _episode("b", "720", 0.57, 146, "likely") | {"provider": "p", "magnet_url": magnet}],
                              runtime="44 min")}

    class Finder:
        def __init__(self) -> None:
            self._inflight: dict[tuple[Any, ...], _Search] = {}
            self._cache = {("a", "series", "tt1", 1, 1): _Search(found)}

    class State:
        def __init__(self) -> None:
            self.releases = Finder()

    state = State()
    watch.note_play_add(state, "cd" * 20)
    watch.note_play_candidates(state, "a", "cd" * 20, {"provider": "p", "title": "b", "torrent_url": None,
                                                       "magnet_url": magnet})
    entry = watch._play_stages(state)["cd" * 20]
    assert entry["chosen_rank"] == 0
    assert (entry.get("lead_why"), entry.get("lead_slow")) == ("direct", "converted")


# ------------------------------------------------------------------ 3. the warm that took the press's copy


def test_a_press_overtakes_its_own_warm_still_resolving_and_its_copy_is_the_engine_s_play_add(
        film, fake_qbit: GreedyQbit, opening: OpeningDouble) -> None:  # noqa: F811
    """BUG-warm-vs-press.md, as one deterministic interleaving: the Play lookup starts greedy's warm of the top copy,
    its link resolving (outside the lock); the press's ``claim`` runs and finds no warm; the warm is let go and lands
    BEFORE the press's own add reaches the engine. On 3623bf1 the engine then holds the copy as a warm and the press's
    add is refused (production: answered "Ok." with no entry, then 20 s unlisted), so the press's copy goes to
    qBittorrent while the warm holds the swarm. Now the claim overtakes that start: no warm lands, and the press's copy
    is the engine's Play add at once."""
    client = film.client
    layer = _layer(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    gate = asyncio.Event()
    resolve, claim = layer._resolve, layer.claim

    async def held_resolve(release: dict[str, Any]) -> tuple[str, str | bytes] | None:
        await gate.wait()  # production: a 6-14 s catalog .torrent fetch
        return await resolve(release)

    async def claim_then_warm(account: str | None, info_hash: str, *, adopt: bool = True) -> bool:
        claimed = await claim(account, info_hash, adopt=adopt)
        starting = set(layer._tasks)
        gate.set()  # the warm's link arrives between the press's claim and its add ...
        if starting:
            await asyncio.wait(starting, timeout=5)  # ... and its ``_start`` runs to the end before the add
        return claimed

    layer._resolve = held_resolve  # type: ignore[method-assign]
    layer.claim = claim_then_warm  # type: ignore[method-assign]
    client.get(URL, params=PLAY)
    assert wait_until(lambda: layer._starting, 5), "the scenario: the lookup's warm is being started"
    assert not opening.warms
    pressed = _press(client, release)
    assert pressed["info_hash"].lower() == digest and pressed["joined"] is False
    wait_until(lambda: not layer._tasks, 5)
    assert digest not in opening.warms, "the warm took the copy the press was adding"
    assert not layer._warms
    router = client.app.state.cs.qbit
    assert router.engine_for(digest) is router.opening, "the press's copy is the engine's Play add"
    assert fake_qbit.actions()["add"] == 0, "nothing went to qBittorrent"


def test_a_later_offer_of_the_claimed_copy_never_warms_it_before_the_press_s_add(
        film, fake_qbit: GreedyQbit, opening: OpeningDouble) -> None:  # noqa: F811
    """The desk's review (round 3): ``claim`` cancelled only a warm already starting. A sheet still polling after Play
    offers again, and that fresh start can land before the press's add. Deterministic: the lookup's own offer is held
    back; after the press's claim, the same lookup offers again and its ``_start`` runs to its end before the add.
    Fails before (the warm holds the copy; the press goes to qBittorrent)."""
    client = film.client
    layer = _layer(client)
    release = _top(client)
    digest = release["magnet_url"].lower().split("btih:")[1][:40]
    offered: list[tuple[Any, ...]] = []
    offer, claim = layer.offer, layer.claim

    def held_offer(account: str, key: tuple[Any, ...], found: dict[str, Any]) -> None:
        offered.append((account, key, found))  # the lookup's own warm: not started (overtaken, or still resolving)

    async def claim_then_offer(account: str | None, info_hash: str, *, adopt: bool = True) -> bool:
        claimed = await claim(account, info_hash, adopt=adopt)
        offer(*offered[-1])  # the sheet's next poll, between the claim and the press's add ...
        if layer._tasks:
            await asyncio.wait(set(layer._tasks), timeout=5)  # ... its ``_start`` runs to its end first
        return claimed

    layer.offer = held_offer  # type: ignore[method-assign]
    layer.claim = claim_then_offer  # type: ignore[method-assign]
    client.get(URL, params=PLAY)
    assert offered, "the scenario: the Play lookup offered its top copy"
    pressed = _press(client, release)
    assert pressed["info_hash"].lower() == digest and pressed["joined"] is False
    wait_until(lambda: not layer._tasks, 5)
    assert digest not in opening.warms, "a later offer warmed the copy the press was adding"
    router = client.app.state.cs.qbit
    assert router.engine_for(digest) is router.opening and fake_qbit.actions()["add"] == 0


class _Layer(greedy.Greedy):
    """The layer with its clients' looks stubbed (the real signatures): ``claim``'s own bookkeeping only."""

    def __init__(self) -> None:
        class State:
            qbit = None

        super().__init__(State())
        self.gone: list[tuple[tuple[str, ...], bool]] = []

    async def _rows(self, *, fresh: bool = False) -> dict[str, dict[str, Any]]:
        return {}

    async def _held(self, warms: list[greedy.Warm] | None = None, also: tuple[str, ...] = ()) -> set[str]:
        return set()

    async def _gone(self, hashes: list[str], *, dummy: bool = False, engine: bool = False,
                    files: bool = True) -> None:
        self.gone.append((tuple(hashes), dummy))


def test_a_press_s_claim_holds_only_its_own_account_s_warms_of_that_copy(monkeypatch) -> None:
    """Rule 9, the member-A/B test of ``Greedy._claimed`` (caps of one: one entry per account): A's claim of X keeps
    only A's own starts off X, for CLAIM_HOLD; B's claims never evict A's entry; A's next replaces it; and B's claim
    does the same work whether or not A claimed that copy first."""
    x, y = "ab" * 20, "cd" * 20
    fresh, after_a = _Layer(), _Layer()
    asyncio.run(after_a.claim("a", x))
    assert after_a._claimed_by("a", x) and not after_a._claimed_by("b", x) and not after_a._claimed_by("a", y)
    asyncio.run(fresh.claim("b", x))
    asyncio.run(after_a.claim("b", x))
    assert fresh.gone == after_a.gone[1:], "B's claim of X does the same work whether or not A claimed X"
    assert after_a._claimed_by("a", x), "B's claim never evicts A's"
    asyncio.run(after_a.claim("a", y))
    assert after_a._claimed_by("a", y) and not after_a._claimed_by("a", x), "A's next claim replaces its own"
    later = greedy.time.monotonic() + greedy.CLAIM_HOLD + 1
    monkeypatch.setattr(greedy.time, "monotonic", lambda: later)
    assert not after_a._claimed_by("a", y), "gone after CLAIM_HOLD"


def test_a_press_drops_only_its_own_account_s_start() -> None:
    """``claim`` overtakes its own account's start (fails before: it stayed). Rule 9's half: another account's stays
    (``browse`` alone drops those, whatever they warm), and a claim with no member (ready-ahead, Follow) drops none."""
    layer = _Layer()
    a, b = object(), object()
    layer._starting.update({"a": a, "b": b})
    asyncio.run(layer.claim(None, "ab" * 20))
    assert layer._starting == {"a": a, "b": b}
    asyncio.run(layer.claim("b", "ab" * 20))
    assert layer._starting == {"a": a}
