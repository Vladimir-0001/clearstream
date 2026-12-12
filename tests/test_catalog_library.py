"""Library selection rules owned by catalog (live audit round 2)."""

import time

from app.routers.playback import CONTINUE_AFTER
try:
    from tests.test_library import seed_show
except ImportError:  # public export: private test tooling, see private_only.txt
    seed_show = None


def test_library_continue_watching_picks_the_newest_episode_like_home(authed, media_root):
    """Library's Continue watching picked an older in-progress episode than Home (library.py first match)."""
    seed_show(authed, media_root)
    media = {i["rel_path"]: i["id"] for i in authed.get("/api/media").json()["items"]}
    s1e1 = next(v for k, v in media.items() if "S01E01.1080p" in k)
    s1e3 = next(v for k, v in media.items() if "S01E03" in k)
    now = time.time()
    # Episode 1 (listed first in file order) is the older watch; episode 3 is the newest: Home leads with it.
    for media_id, at in ((s1e1, now - 600), (s1e3, now - 60)):
        body = {"position": CONTINUE_AFTER + 60, "duration": 2400, "observed_at": at}
        assert authed.put(f"/api/playback/{media_id}", json=body).status_code == 204
    home = authed.get("/api/playback").json()[0]["media"]["id"]
    library = authed.get("/api/library", params={"status": "watching"}).json()["items"][0]["resume"]["media"]["id"]
    assert home == library == s1e3


def _pack(key, kind, tier, seasons, seeders, size_gb):
    return {"key": key, "title": key, "kind": kind, "seasons": seasons, "episodes": [], "english": True, "tier": tier,
            "tier_label": {"720": "HD 720p", "1080": "Full HD 1080p"}[tier], "availability": {"level": "good"},
            "seeders": seeders, "size_bytes": size_gb << 30, "score": 100}


def test_completion_plan_avoids_and_warns_about_downgrading_owned_episodes(authed, media_root, monkeypatch):
    """Round-2 audit: the plan offered one 82 GB 720p series pack that would replace an owned better copy."""
    state = seed_show(authed, media_root)  # owns S01E01 and S01E03 in 1080p
    series_720 = _pack("series-720", "series", "720", [], 300, 82)
    season_1080 = _pack("season-1080", "season", "1080", [1], 40, 9)
    offered = {"packs": [series_720, season_1080]}

    async def find(title, season, episode, wait=None, **_):
        packs = [{"release": r, "alternates": []} for r in offered["packs"]]
        return {"choices": [], "packs": packs, "errors": []}

    monkeypatch.setattr(state.releases, "find", find)
    data = authed.get("/api/library/series/tt1234567/plan").json()
    step = data["downloads"][0]
    assert step["release"]["key"] == "season-1080" and step["downgrades"] == [] and step["warning"] is None
    assert [r["key"] for r in step["alternatives"]] == ["series-720"]  # still offered, as a choice
    offered["packs"] = [series_720]  # nothing else: take it, but say what it costs
    step = authed.get("/api/library/series/tt1234567/plan").json()["downloads"][0]
    assert step["release"]["key"] == "series-720"
    assert [(d["episode"], d["owned"]) for d in step["downgrades"]] == [(1, "1080"), (3, "1080")]
    assert step["warning"] == "Includes 2 episodes you already have in better quality; this copy is HD 720p."
