"""Title grouping and episode coverage, with no external services or real downloads."""

from __future__ import annotations

import asyncio

from app import entertainment
from app.entertainment import Episode, Title
from app.releases import Match, Rejection, Target, match_release
from app.routers.library import episode_inventory, file_identity, summary


def test_file_identity_preserves_show_and_year():
    assert file_identity({"rel_path": "Larkspur.S01E03.1080p.WEB.mkv", "kind": "video"}) == ("series", "Larkspur", "")
    assert file_identity({"rel_path": "Saltmarrow (1997) REMASTERED 1080p.mkv", "kind": "video"}) == (
        "movie",
        "Saltmarrow",
        "1997",
    )
    assert file_identity({"rel_path": "The.Show.2x03.Pilot.mp4", "kind": "video"}) == ("series", "The Show", "")


def test_file_identity_keeps_numbers_that_belong_to_the_title():
    def movie(rel_path: str) -> tuple[str, str, str]:
        return file_identity({"rel_path": rel_path, "kind": "video"})

    assert movie("Glass.Meridian.2049.2017.1080p.BluRay.x264.mkv") == ("movie", "Glass Meridian 2049", "2017")
    assert movie("Glass Meridian 2049 (2017) [1080p].mkv") == ("movie", "Glass Meridian 2049", "2017")
    assert movie("Glass.Meridian.2049.1080p.WEB.mkv") == ("movie", "Glass Meridian 2049", "")  # 2049 isn't a release year
    assert movie("2001.A.Space.Odyssey.1968.2160p.mkv") == ("movie", "2001 A Space Odyssey", "1968")
    assert movie("1917.2019.1080p.mkv") == ("movie", "1917", "2019")
    assert movie("1917.1080p.mkv") == ("movie", "1917", "")
    assert movie("Skalvan (1922) Criterion (1080p BluRay x265 10bit Reelsmith).mkv") == ("movie", "Skalvan", "1922")
    assert movie("Doctor.Who.2005.S01E01.720p.mkv") == ("series", "Doctor Who", "2005")


def test_inventory_deduplicates_files_and_excludes_unaired_and_unknown_dates():
    title = Title(
        id="tt1234567",
        kind="series",
        title="Example",
        episodes=[
            Episode(season=1, episode=i, title=str(i), released=date)
            for i, date in [(1, "2020-01-01"), (2, "2020-01-02"), (3, "2020-01-03"), (4, "2099-01-01"), (5, "")]
        ],
    )
    local = [{"season": 1, "episodes": [1], "media": {"id": i}} for i in (1, 2)]
    downloads = [{"season": 1, "seasons": [1], "episodes": [3], "phase": "downloading"}]
    episodes = episode_inventory(title, local, downloads)
    assert [e["status"] for e in episodes] == ["ready", "missing", "downloading", "upcoming", "unknown"]
    assert summary(episodes) == {
        "ready": 1,
        "missing": 1,
        "downloading": 1,
        "upcoming": 1,
        "unknown": 1,
        "total": 5,
        "specials_ready": 0,  # day 2 (F4): ready specials, counted apart
        "seasons": 1,
        "complete": False,
    }


def test_season_lookup_rejects_individual_episodes():
    target = Target("series", "tt1234567", "Example", season=1)
    assert isinstance(match_release("Example S01 1080p", target), Match)
    assert isinstance(match_release("Example S01E02 1080p", target), Rejection)
    assert isinstance(match_release("Example S02 1080p", target), Rejection)


def seed_show(client, media_root):
    state = client.app.state.cs
    videos = [
        {"season": 1, "episode": i, "title": f"Episode {i}", "released": "2020-01-01T00:00:00Z"} for i in range(1, 5)
    ]
    videos.append({"season": 2, "episode": 1, "title": "Future", "released": "2099-01-01T00:00:00Z"})
    state.entertainment._write_cache(
        "/meta/series/tt1234567.json",
        {"meta": {"id": "tt1234567", "name": "Example", "releaseInfo": "2020", "videos": videos}},
    )
    # The admin opened it before: its own copy (PT-88: a member's reads come from its own rows; no Cinemeta here).
    state.entertainment._write_cache(
        entertainment.member_key("admin", "/meta/series/tt1234567.json"),
        {"meta": {"id": "tt1234567", "name": "Example", "releaseInfo": "2020", "videos": videos}},
    )
    for name in ["Example.S01E01.720p.mkv", "Example.S01E01.1080p.mkv", "Example.S01E03.1080p.mkv"]:
        (media_root / name).write_bytes(b"video")
    state.indexer.scan()
    return state


def test_collection_groups_all_episodes_before_pagination(authed, media_root):
    seed_show(authed, media_root)
    data = authed.get("/api/library?kind=series&page_size=1").json()
    assert data["total"] == 1
    show = data["items"][0]
    assert show["name"] == "Example" and show["file_count"] == 3
    assert show["summary"]["ready"] == 2
    assert show["summary"]["missing"] == 2
    assert show["summary"]["upcoming"] == 1
    assert show["seasons"][0]["missing"] == 2
    assert authed.get("/api/library?kind=series&status=missing").json()["total"] == 1
    assert authed.get("/api/library?kind=series&status=complete").json()["total"] == 0
    assert authed.get("/api/library?q=Example").json()["total"] == 1


def test_preallocated_episode_is_downloading_not_ready(authed, media_root, fake_qbit):
    seed_show(authed, media_root)
    fake_qbit.torrents["a" * 40] = {
        "hash": "a" * 40,
        "name": "Example.S01E03.1080p.mkv",
        "progress": 0.3,
        "state": "downloading",
    }
    data = authed.get("/api/library/series/tt1234567/episodes").json()
    assert data["summary"]["ready"] == 1 and data["summary"]["downloading"] == 1
    assert next(e for e in data["episodes"] if e["episode"] == 3)["status"] == "downloading"
    collection = authed.get("/api/library?kind=series").json()["items"][0]
    assert collection["summary"]["ready"] == 1


def test_completion_plan_prefers_pack_without_starting_downloads(authed, media_root, fake_qbit, monkeypatch):
    state = seed_show(authed, media_root)
    calls = []

    async def find(title, season, episode, wait=None, **_):
        calls.append((season, episode))
        release = {
            "key": "pack",
            "title": "Example Complete Series",
            "kind": "series",
            "seasons": [],
            "episodes": [],
            "english": True,
            "tier": "1080",
            "availability": {"level": "good"},
            "size_bytes": 500,
            "score": 100,
        }
        return {"choices": [], "packs": [{"release": release, "alternates": []}], "errors": []}

    monkeypatch.setattr(state.releases, "find", find)
    data = authed.get("/api/library/series/tt1234567/plan").json()
    assert data["missing"] == data["covered"] == 2
    assert len(data["downloads"]) == 1 and data["unresolved"] == []
    assert calls == [(None, None)]
    assert fake_qbit.added == []


def test_library_requires_login(client):
    assert client.get("/api/library").status_code == 401
    assert client.get("/api/library/series/tt1234567/plan").status_code == 401


def test_season_plan_prefers_season_pack_and_reports_unavailable_gaps(authed, media_root, fake_qbit, monkeypatch):
    state = seed_show(authed, media_root)

    async def find(title, season, episode, wait=None, **_):
        release = {
            "key": str(season),
            "title": "Example Complete" if season is None else "Example Season 1",
            "kind": "series" if season is None else "season",
            "seasons": [] if season is None else [1],
            "episodes": [],
            "english": True,
            "tier": "1080",
            "availability": {"level": "good"},
            "size_bytes": 500,
            "score": 100,
        }
        return {"choices": [], "packs": [{"release": release, "alternates": []}], "errors": []}

    monkeypatch.setattr(state.releases, "find", find)
    data = authed.get("/api/library/series/tt1234567/plan?season=1").json()
    assert data["downloads"][0]["release"]["kind"] == "season"
    assert data["covered"] == 2 and fake_qbit.added == []

    async def empty(title, season, episode, wait=None, **_):
        return {"choices": [], "packs": [], "errors": []}

    monkeypatch.setattr(state.releases, "find", empty)
    data = authed.get("/api/library/series/tt1234567/plan").json()
    assert data["covered"] == 0 and len(data["unresolved"]) == 2


def test_completion_plan_keeps_what_was_found_while_a_source_is_slow(authed, media_root, upstream, monkeypatch):
    """"Get missing episodes" waited 80 s for a slow source, then reported nothing found (audit 2026-11-17)."""
    import threading
    import time

    import httpx

    from app.routers import library
    from tests.test_releases import _feed, _indexers_xml

    seed_show(authed, media_root)  # S01E02 and S01E04 are missing
    gate = threading.Event()

    def torznab(request):
        params, path = request.url.params, request.url.path
        if params["t"] == "indexers":
            return httpx.Response(200, text=_indexers_xml(("fast", "Fast", "q", [5000]), ("slow", "Slow", "q", [5000])))
        if "/indexers/slow/" in path:
            async def stall():  # a source that takes far longer than anyone waits (60 s a query; the gate ends it)
                for _ in range(1200):
                    if gate.is_set():
                        break
                    await asyncio.sleep(0.05)
                return httpx.Response(200, text=_feed([]))

            return stall()
        if params.get("ep") == "2":
            return httpx.Response(200, text=_feed([("Example S01E02 1080p WEB H264-FAST", 2**30, 40, None)]))
        return httpx.Response(200, text=_feed([]))

    for name in ("all", "fast", "slow"):
        upstream.routes[f"index.example/api/v2.0/indexers/{name}/results/torznab/api"] = torznab
    body = {"id": "catalog_agg", "name": "Rackett", "api_key": "private",
            "url": "http://index.example/api/v2.0/indexers/all/results/torznab/api"}
    assert authed.put("/api/catalogs", json=body).status_code == 204
    # Day 17: 0.5 s per lookup and 4 s in all failed once in a loaded full run (covered 0: the fast source's answer,
    # or the episode lookups' turn, came too late). Each of the plan's four rounds (series, seasons, series again,
    # episodes) waits out the slow source for LOOKUP_SECONDS: 2 s each gives the fast answer 4x the room, and the
    # plan's own deadline is far enough off never to cut the episodes' round short.
    lookup = 2.0
    monkeypatch.setattr(library, "LOOKUP_SECONDS", lookup)
    monkeypatch.setattr(library, "PLAN_SECONDS", 30.0)
    # About slow sources, not the plan pool's cap (tests/test_pentest_limits.py): its four searches stay in flight.
    from app.routers import entertainment
    monkeypatch.setattr(entertainment, "PLAN_SEARCHES_IN_FLIGHT", 8)
    started = time.monotonic()
    try:
        data = authed.get("/api/library/series/tt1234567/plan").json()
    finally:
        gate.set()
    # Four rounds of one lookup wait each, with room for a loaded host; the slow source alone would take 60 s a query.
    assert time.monotonic() - started < 4 * lookup + 12
    assert data["missing"] == 2 and data["covered"] == 1
    assert [d["release"]["title"] for d in data["downloads"]] == ["Example S01E02 1080p WEB H264-FAST"]
    assert [e["episode"] for e in data["unresolved"]] == [4]
    # A note, not an error: web prefixed errors with "Some sources could not be checked:" (round-2 audit).
    assert data["notes"] == ["Some sources were still searching; check again shortly for more."]
    assert data["incomplete"] is True and "Some sources were still searching" not in " ".join(data["errors"])


def test_season_folder_layout_matches_episode():
    from app.watch import _local_match

    row = {"rel_path": "Example/Season 2/E03 - Episode Title.mkv", "kind": "video"}
    assert file_identity(row) == ("series", "Example", "")
    match = _local_match(row["rel_path"], Target("series", "tt1234567", "Example"))
    assert match.seasons == [2] and match.episodes == [3]
