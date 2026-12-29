"""Getplay lead 1 (docs/notes/get-and-play/quality-partners.md): under "Prefer best quality", the race's partners and
Get & play's next tries come from the Recommended copy's tier first. ``_play_key`` ranked by start cost before tier,
so behind a 4K lead every 1080p copy (cost 0) came before the other 4K copies (cost 3): both partner slots went to
1080p, and #297's giant-piece wake and #336's early copy (both read the partners) found no 4K copy to start."""

from __future__ import annotations

from typing import Any

from app import race, releases
from app.routers.entertainment import play_order


def _rel(name: str, tier: str, gb: float, seeders: int | None, **extra: Any) -> dict[str, Any]:
    return {"title": name, "tier": tier, "size_bytes": int(gb * 2**30), "seeders": seeders, "languages": [],
            "english": True, "kind": "movie", "provider": "p", "magnet_url": f"magnet:?xt=urn:btih:{name}",
            "quality": {"resolution": int(tier)}, **extra}


# The audit's list: a 65 GiB 4K remux with few seeders leads (best quality takes the biggest 4K), two well shared
# 1080p copies, two healthy 4K web copies.
COPIES = [("remux", "2160", 65.0, 6), ("web big", "2160", 14.0, 180), ("web small", "2160", 7.0, 9),
          ("hd one", "1080", 3.0, 120), ("hd two", "1080", 2.0, 80)]


def _order(prefer: str, copies: list[tuple[str, str, float, int | None]] = COPIES) -> list[dict[str, Any]]:
    rows = [_rel(*c) for c in copies]
    return play_order({"choices": releases.group(rows, runtime="120 min", prefer=prefer)})


def test_best_quality_races_and_tries_the_leads_tier_first() -> None:
    """Fails before: the partners were the two 1080p copies, and the next try was 1080p."""
    order = _order("quality")
    lead = order[0]
    assert lead["title"] == "remux", "the pick itself is unchanged"
    assert [r["tier"] for r in order] == ["2160", "2160", "2160", "1080", "1080"]
    assert [p["title"] for p in race.partners(order, lead)] == ["web big", "web small"]


def test_the_4k_partners_reach_the_giant_piece_wake_and_the_early_copy() -> None:
    """#297's wake (``_giant_partners``) and #336's early copy (``_early_fits``) read the race's partners: with 4K
    partners there, a 32 MiB-piece lead with an empty head wakes a 4K one (before, the list was empty)."""
    order = _order("quality")
    lead = order[0]
    chosen = race.partners(order, lead)
    r = race.Race("alice", "movie", "id1", handle="a" * 40, tier="2160", chosen=chosen)
    own = race.Copy("a" * 40, False, piece_size=32 * 2**20)
    found = race._giant_partners(r, own)
    assert found and all(p["tier"] == "2160" for p in found)
    assert all(p["tier"] == "2160" for p in chosen if race._early_fits(p, lead))


def test_a_lower_tier_still_races_when_the_lead_is_the_only_4k() -> None:
    """A lower tier keeps the place and timing it has today when the lead's tier has nobody else: one tier down,
    started by the ordinary slow rules (unchanged here)."""
    order = _order("quality", [c for c in COPIES if c[0] in ("remux", "hd one", "hd two")])
    assert [p["tier"] for p in race.partners(order, order[0])] == ["1080", "1080"]


def test_a_lower_tier_fills_a_slot_the_leads_tier_cannot() -> None:
    order = _order("quality", [c for c in COPIES if c[0] != "web small"])
    assert [p["title"] for p in race.partners(order, order[0])] == ["web big", "hd one"]


def test_the_other_preferences_keep_their_order() -> None:
    """Only "Prefer best quality" changes: balanced, smaller and more sources rank as before (start cost first)."""
    for prefer in ("balanced", "smaller", "seeders"):
        order = _order(prefer)
        rows = [_rel(*c) for c in COPIES]
        choices = releases.group(rows, runtime="120 min", prefer=prefer)
        lead = next(c["release"] for c in choices if c.get("recommended"))
        rest = sorted((r for c in choices for r in (c["release"], *c["alternates"]) if r is not lead),
                      key=lambda r: releases._play_key(r, None, prefer))
        assert [r["title"] for r in order[1:]] == [r["title"] for r in rest], prefer


def test_a_dead_or_unlisted_lead_tier_copy_never_goes_ahead_of_healthy_1080p() -> None:
    """#1262 r1 (the desk's blocker): a stalled remux, then a 4K with one seeder and one with no count. Fails before:
    remux, unknown 4K, dead 4K, then the 1080p copies, so the web's three tries never reached a healthy copy."""
    order = _order("quality", [("remux", "2160", 65.0, 6), ("dead 4k", "2160", 14.0, 1),
                               ("unknown 4k", "2160", 7.0, None), ("hd 120", "1080", 3.0, 120),
                               ("hd 80", "1080", 2.0, 80)])
    assert [r["title"] for r in order] == ["remux", "hd 120", "hd 80", "unknown 4k", "dead 4k"], "the base's order"
    assert releases.LEAD_TIER_SEEDERS == race.RACE_MIN_SEEDERS
