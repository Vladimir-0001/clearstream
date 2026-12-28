"""#297 (docs/GET-AND-PLAY.md "Day 51: a big opening gives way within best quality"): with "Prefer best quality", a
copy whose opening is big (a season pack, or a file with 16 MiB pieces) gives way only to a quick copy of its OWN tier
(and its HDR / Dolby Vision). With no such copy it stays Recommended, and the quick copy of the tier below is named
(`quick_other`) for the one-tap "Taking a while — try 1080p" on the Play wait. The real piece size decides when known."""

from __future__ import annotations

import time
from types import SimpleNamespace

from app import race, releases
from tests.engine_swarm import MiB
from tests.test_riptide_neon_s2_s4 import _copy, _recommended


def _pick(copies: list[dict], prefer: str = "quality") -> list[dict]:
    return releases.group(copies, runtime="50 min", prefer=prefer)


def _lead(choices: list[dict]) -> dict:
    return next(c for c in choices if c.get("recommended"))


def _hdr(r: dict, hdr: str) -> dict:
    return {**r, "quality": {**r["quality"], "hdr": hdr}}


def test_a_4k_remux_with_only_1080p_singles_keeps_4k_and_names_the_quick_one() -> None:
    """The TV press (16+ GB, 50 s): best quality is kept; no silent step down. The quick 1080p copy is one tap away."""
    huge = _copy("Film.2160p.Remux", "2160", 17.0, 40)
    good = _copy("Film.1080p.WEB-DL", "1080", 2.1, 30)
    assert releases.estimated_piece_bytes(huge) == 16 * MiB
    lead = _lead(_pick([huge, good]))
    assert lead["release"]["title"] == huge["title"]
    assert lead["quick_other"] == good["title"]
    # no well-shared quick copy below: nothing is offered (the plain "try another version" stays)
    weak = _copy("Film.1080p.x264", "1080", 2.1, 3)
    assert "quick_other" not in _lead(_pick([huge, weak]))
    # a 4K with ordinary pieces has nothing to offer either
    plain = _copy("Film.2160p.WEB-DL", "2160", 6.0, 40)
    assert "quick_other" not in _lead(_pick([plain, good]))


def test_the_same_with_a_small_4k_single_gives_way_within_its_tier() -> None:
    huge = _copy("Film.2160p.Remux", "2160", 17.0, 40)
    small = _copy("Film.2160p.WEB-DL", "2160", 6.0, 20)
    good = _copy("Film.1080p.WEB-DL", "1080", 2.1, 30)
    assert releases.estimated_piece_bytes(small) == 4 * MiB
    lead = _lead(_pick([huge, small, good]))
    assert lead["release"]["title"] == small["title"]
    assert lead["why"].startswith("quick") and "opening" in lead["slow"]
    assert huge in [r for c in _pick([huge, small, good]) for r in (c["release"], *c["alternates"])]


def test_hdr_and_dolby_vision_count_as_part_of_the_tier() -> None:
    """A Dolby Vision remux never gives way to a plain 4K, and an HDR one not to SDR; a quick DV copy does win."""
    dv = _hdr(_copy("Film.2160p.DV.Remux", "2160", 17.0, 40), "Dolby Vision")
    plain = _copy("Film.2160p.WEB-DL", "2160", 6.0, 20)
    hdr_small = _hdr(_copy("Film.2160p.HDR.WEB-DL", "2160", 6.0, 20), "HDR")
    assert _recommended(_pick([dv, plain]))["title"] == dv["title"]
    assert _recommended(_pick([dv, hdr_small]))["title"] == dv["title"]
    dv_small = _hdr(_copy("Film.2160p.DV.WEB-DL", "2160", 6.0, 20), "Dolby Vision")
    assert _recommended(_pick([dv, dv_small]))["title"] == dv_small["title"]
    hdr = _hdr(_copy("Film.2160p.HDR.Remux", "2160", 17.0, 40), "HDR")
    assert _recommended(_pick([hdr, plain]))["title"] == hdr["title"]


def test_a_4k_season_pack_against_a_4k_single_episode() -> None:
    """The iPhone walk (#297): one episode, and the sheet led with a 4K season pack. A 4K single episode wins; with only
    a 1080p single, the 4K pack stays and the 1080p one is named for the one tap."""
    for per_episode, pack in ((0.3, 2.4), (2.4, 19.2)):
        pack_4k = _copy("Show.S01.2160p.WEB-DL", "2160", per_episode, 40, pack_gb=pack, kind="season")
        single_4k = _copy("Show.S01E04.2160p.WEB-DL", "2160", 3.0, 15)
        single = _copy("Show.S01E04.1080p.WEB-DL", "1080", 1.36, 25)
        choices = _pick([pack_4k, single_4k, single])
        lead = _lead(choices)
        assert lead["release"]["title"] == single_4k["title"], (per_episode, pack)
        assert choices[0] is lead
        lead = _lead(_pick([pack_4k, single]))
        assert lead["release"]["title"] == pack_4k["title"], (per_episode, pack)
        assert lead["quick_other"] == single["title"]


def test_a_known_4mib_piece_size_on_a_20gib_file_stays_put() -> None:
    """The real piece size wins over the 16 GiB estimate, both ways."""
    known_small = {**_copy("Film.2160p.Remux", "2160", 20.0, 40), "piece_length": 4 * MiB}
    good = _copy("Film.1080p.WEB-DL", "1080", 2.1, 30)
    small = _copy("Film.2160p.WEB-DL", "2160", 6.0, 20)
    assert releases.estimated_piece_bytes(known_small) == 4 * MiB
    lead = _lead(_pick([known_small, small, good]))
    assert lead["release"]["title"] == known_small["title"] and "quick_other" not in lead
    known_big = {**_copy("Film.2160p.Big", "2160", 12.0, 40), "piece_length": 16 * MiB}
    assert _recommended(_pick([known_big, small, good]))["title"] == small["title"]


def test_best_quality_keeps_a_big_opening_when_nothing_quick_is_well_shared() -> None:
    """A big opening stays when the same-tier copy is weak or itself a pack."""
    pack_4k = _copy("Show.S01.2160p.WEB-DL", "2160", 2.4, 40, pack_gb=19.2, kind="season")
    weak = _copy("Show.S01E04.2160p.WEB-DL", "2160", 3.0, 6)
    other_pack = _copy("Show.S01.2160p.HEVC", "2160", 2.0, 50, pack_gb=16.0, kind="season")
    for other in (weak, other_pack):
        assert _recommended(_pick([pack_4k, other]))["title"] == pack_4k["title"], other["title"]


def test_a_compact_pack_that_truly_starts_as_fast_keeps_best_quality() -> None:
    """The exception: one season, small pieces (4 MiB at most: the swarm's 9.0 s against 5.4 s for 1 MiB at 2.45
    MB/s), as well shared and no costlier to start. It keeps Recommended under best quality; a giant one doesn't."""
    compact = _copy("Show.S01.1080p.BluRay", "1080", 1.6, 30, pack_gb=6.0, kind="season")
    single = _copy("Show.S01E04.1080p.WEB-DL", "1080", 1.2, 30)
    assert releases.estimated_piece_bytes(compact) == 4 * MiB
    assert _recommended(_pick([compact, single]))["title"] == compact["title"]
    giant = _copy("Show.S01.1080p.BluRay.Big", "1080", 1.6, 30, pack_gb=40.0, kind="season")
    assert _recommended(_pick([giant, single]))["title"] == single["title"]
    series = _copy("Show.S01-S03.1080p", "1080", 1.6, 60, pack_gb=6.0, kind="series", seasons=[1, 2, 3])
    assert _recommended(_pick([series, single]))["title"] == single["title"]
    less_shared = _copy("Show.S01.1080p.BluRay.Few", "1080", 1.6, 12, pack_gb=6.0, kind="season")
    assert _recommended(_pick([less_shared, single]))["title"] == single["title"]


def test_other_preferences_are_unchanged() -> None:
    """Balanced, smaller and more sources already led with the single here; they still do, never name a quick_other,
    and a weak single still never beats a healthy pack."""
    pack_4k = _copy("Show.S01.2160p.WEB-DL", "2160", 2.4, 40, pack_gb=19.2, kind="season")
    single = _copy("Show.S01E04.1080p.WEB-DL", "1080", 1.36, 25)
    for prefer in ("balanced", "smaller", "seeders"):
        lead = _lead(_pick([pack_4k, single], prefer))
        assert lead["release"]["title"] == single["title"] and "quick_other" not in lead, prefer
    weak = _copy("Show.S01E04.1080p.x264", "1080", 1.2, 2)
    healthy = _copy("Show.S01.1080p.x264", "1080", 1.2, 40, pack_gb=40.0)
    assert _recommended(_pick([weak, healthy], "balanced"))["title"] == healthy["title"]


def test_a_16mib_4k_press_wakes_a_quick_4k_partner_but_never_a_lower_tier_or_less_hdr() -> None:
    """The race helps within the tier: a 16 MiB 4K press with nothing verified wakes a 4K partner with 4 MiB pieces at
    once (23.6 s against 9.0 s to the opening in the swarm), but not an 8 MiB one, a 1080p one, or a plain 4K partner
    for a Dolby Vision press."""
    now = 101.2
    press = race.Copy("aa" * 20, partner=False, piece_size=16 * MiB)
    press.samples.append((now, 2 * MiB))

    def slow(partner: dict, picture: int = 0) -> str | None:
        r = race.Race("alice", "movie", "tt2160", "aa" * 20, tier="2160", picture=picture)
        r.chosen, r.pressed_at = [partner], 100.0
        return race._slow(r, press, now)

    quick = _copy("Film.2160p.WEB-DL", "2160", 6.0, 20)
    assert slow(quick) == "giant piece"
    assert slow(_copy("Film.2160p.WEB-DL.Big", "2160", 12.0, 20)) is None  # 8 MiB: not quick enough to be worth it
    assert slow(_copy("Film.1080p.WEB-DL", "1080", 2.1, 30)) is None  # never a silent step down
    assert slow(quick, picture=2) is None
    assert slow(_hdr(quick, "Dolby Vision"), picture=2) == "giant piece"


def test_a_giant_piece_wake_starts_only_the_quick_4k_partner_and_the_rest_wait(monkeypatch) -> None:
    """#1174 r1 (the desk): a 16 MiB Dolby Vision 4K press with a quick DV 4K partner AND a plain 1080p one. The
    "giant piece" wake starts the DV 4K partner alone; the 1080p one starts only once the press is slow by the
    ordinary rules (here: no first MiB 8 s on), never at the wake, where it could win a silent step down."""
    started: list[list[str]] = []

    async def _nothing() -> None:
        return None

    def fake_start(state, run, chosen):
        started.append([p["title"] for p in chosen])
        run.filled = True
        return _nothing()

    monkeypatch.setattr(race, "_start", fake_start)
    monkeypatch.setattr(race, "_spawn", lambda coro, **kw: coro.close())
    h = "aa" * 20
    dv_quick = _hdr(_copy("Film.2160p.DV.WEB-DL", "2160", 6.0, 20), "Dolby Vision")
    plain_1080 = _copy("Film.1080p.WEB-DL", "1080", 2.1, 30)
    live = race.Race("alice", "film", "tt2160", h, tier="2160")
    live.picture = 2  # (set after: the base's Race has no ``picture``, and this must fail there on behaviour alone)
    live.chosen = [dv_quick, plain_1080]
    live.copies[h] = race.Copy(h, partner=False)
    state = SimpleNamespace(_races={h: live})
    row = [{"hash": h, "phase": "downloading", "stream": {"head_bytes": 0}}]

    def look(age: float, got: float) -> None:
        live.pressed_at = time.monotonic() - age
        listed = [{"hash": h, "downloaded": got, "size": 17 << 30, "num_seeds": 5, "num_leechs": 3}]
        race.observe(state, "alice", "film", "tt2160", {h}, row, listed, {}, {h: 16 * MiB})

    look(1.2, 0)
    assert live.woke_why == "giant piece"
    assert started == [[dv_quick["title"]]], "the giant-piece wake started a partner below the press's quality"
    look(3.0, 0)  # bytes still coming in time: the ordinary rules don't call the press slow yet
    assert started == [[dv_quick["title"]]]
    look(8.0, 0)  # no first MiB 8 s on: the press is slow, now the rest start too
    assert started == [[dv_quick["title"]], [plain_1080["title"]]]
    look(9.0, 0)
    assert len(started) == 2, "the rest start once"


def test_the_32mib_path_keeps_the_press_hdr_and_tier_too() -> None:
    """#1174 r1: the >= 32 MiB 4K path filters the same way: of a plain 4K, a DV 4K and a 1080p partner, a Dolby Vision
    remux wakes the DV one alone."""
    press = race.Copy("bb" * 20, partner=False, piece_size=32 * MiB)
    press.samples.append((101.2, 2 * MiB))
    plain = _copy("Film.2160p.WEB-DL", "2160", 6.0, 20)
    dv = _hdr(_copy("Film.2160p.DV.WEB-DL", "2160", 12.0, 20), "Dolby Vision")
    low = _copy("Film.1080p.WEB-DL", "1080", 2.1, 30)
    r = race.Race("alice", "movie", "tt2160", "bb" * 20, tier="2160", picture=2)
    r.chosen, r.pressed_at = [plain, dv, low], 100.0
    assert [p["title"] for p in race._giant_partners(r, press)] == [dv["title"]]
    r.picture = 0
    assert [p["title"] for p in race._giant_partners(r, press)] == [plain["title"], dv["title"]]
