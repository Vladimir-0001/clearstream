"""Round 5b, episodes team (docs/EPISODES.md): what made "episode stuff" look broken, from production data.

- Kestrelyn's five library files ("Kestrelyn.S01.E01.2.31.54.1080p.BluRay.x264-QFX.mkv") were read as season packs, so
  the title sheet listed none of them as here and offered Get & play on episodes already on the NAS.
- Mr. Halfway's special is "S00E01 - The Visitor" on disk and S00E02 "The Visitor" in the catalog: the file was
  invisible in the episode list, and the listed special said "Not downloaded".
- The title sheet's Play picked the earliest unfinished episode; availability now says when each file was played
  (``played_at``) and whether it was hidden from Continue watching, so Play follows where the viewer is.
- The round-5 security check (a lookup's season/episode must be in the title's cached episode list) never refuses
  an episode the title sheet shows: both read the same cached catalog entry."""

from __future__ import annotations

import time

import httpx
import pytest

from app.entertainment import Episode, Title, member_key
from app.watch import _local_match, catalog_episodes, target_for
from tests.test_local_index import make_net
from tests.test_releases import _meta

KESTRELYN, HALFWAY = "tt8100005", "tt8100001"
CH_DIR = "Kestrelyn/Season 1"
CH_FILES = [f"Kestrelyn.S01.E0{n}.{name}.1080p.BluRay.x264-QFX.mkv"
            for n, name in ((1, "2.31.54"), (2, "Stay.Very.Still"), (3, "Low.Ground.Dark.Sky"))]
INB_DIR = "Mr. Halfway (2018) REPACK Season 1-3 S01-S03 + Specials (1080p AMZN WEB-DL x265 HEVC 10bit EAC3 5.1 Wraith)"
INB_FILES = [
    "Specials/Mr. Halfway (2018) - S00E01 - The Visitor (576p DVD x265 Wraith).mkv",
    "Season 1/Mr. Halfway (2018) - S01E01 - The First Job (1080p AMZN WEB-DL x265 Wraith).mkv",
    "Season 1/Mr. Halfway (2018) - S01E02 - Everybody Knows Your Name (1080p AMZN WEB-DL x265 Wraith).mkv",
]
AIRED = "2019-05-07T00:00:00.000Z"


def _kestrelyn_meta() -> dict:
    # As Cinemeta lists it (production cache, read-only): five episodes and twelve specials numbered 23-34.
    videos = [{"season": 1, "episode": n, "title": t, "released": AIRED} for n, t in
              ((1, "2:31:54"), (2, "Stay Very Still"), (3, "Low Ground, Dark Sky"), (4, "The Common Good"),
               (5, "Last Watch"))]
    videos += [{"season": 0, "episode": n, "title": f"Inside the Episode - {n}", "released": AIRED} for n in (23, 24)]
    return _meta(KESTRELYN, "Kestrelyn", "series", "2019", videos=videos)


def _halfway_meta(extra: tuple[int, ...] = ()) -> dict:
    videos = [{"season": 0, "episode": 2, "title": "The Visitor", "released": "2005-06-18T00:00:00.000Z"}]
    videos += [{"season": 1, "episode": n, "title": f"Episode {n}", "released": "2018-09-25T00:00:00.000Z"}
               for n in (1, 2, 3, *extra)]
    return _meta(HALFWAY, "Mr Halfway", "series", "2018–2021", videos=videos)


@pytest.fixture
def net(make_client, settings, upstream, media_root):
    n = make_net(make_client, settings, upstream)
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{KESTRELYN}.json"] = lambda r: httpx.Response(
        200, json=_kestrelyn_meta())
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{HALFWAY}.json"] = lambda r: httpx.Response(
        200, json=_halfway_meta())
    for folder, names in ((CH_DIR, CH_FILES), (INB_DIR, INB_FILES)):
        for name in names:
            path = media_root / folder / name
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)
    n.client.app.state.cs.indexer.scan()
    # The library resolver's own lookups of the library's shows, the shared rows it names their files from (PT-88b:
    # a member's opened title sheet is that member's own and never names the household's files).
    catalog = n.client.app.state.cs.entertainment
    catalog._write_cache(f"/meta/series/{KESTRELYN}.json", _kestrelyn_meta())
    catalog._write_cache(f"/meta/series/{HALFWAY}.json", _halfway_meta())
    return n


def _media(client) -> dict[str, int]:
    return {i["rel_path"].rsplit("/", 1)[-1]: i["id"] for i in client.get("/api/media").json()["items"]}


def _local(client, identity: str) -> list[dict]:
    return client.get(f"/api/entertainment/availability/series/{identity}").json()["local"]


# --------------------------------------------------------------------------- separated S01.E01 markers
def test_separated_episode_markers_are_read_as_episodes() -> None:
    title = Title(id=KESTRELYN, kind="series", title="Kestrelyn", year="2019")
    target = target_for(title)
    match = _local_match(f"{CH_DIR}/{CH_FILES[0]}", target)
    assert match is not None and (match.seasons, match.episodes) == ([1], [1])  # was a "season" match, no episodes
    for name, episodes in (("Show.S02.E03.E04.720p.mkv", [3, 4]), ("Show s1 e05 720p.mkv", [5]),
                           ("Show.S01-E07.mkv", [7])):
        found = _local_match(name, target_for(Title(id="tt0000001", kind="series", title="Show")))
        assert found is not None and found.episodes == episodes, name
    # A name with a season and no episode is still no episode.
    assert _local_match("Show S02 1080p/Show.S02.1080p.mkv", target_for(Title(id="tt0000001", kind="series",
                                                                             title="Show"))) is None


def test_kestrelyn_files_are_library_episodes_everywhere(net) -> None:
    client = net.client
    local = _local(client, KESTRELYN)
    assert sorted((m["season"], m["episodes"]) for m in local) == [(1, [1]), (1, [2]), (1, [3])]
    inventory = client.get(f"/api/library/series/{KESTRELYN}/episodes").json()
    ready = {(e["season"], e["episode"]) for e in inventory["episodes"] if e["status"] == "ready"}
    assert ready == {(1, 1), (1, 2), (1, 3)}  # was empty: "Not downloaded" with Get & play on each
    item = next(i for i in client.get("/api/library", params={"kind": "series"}).json()["items"]
                if i["name"] == "Kestrelyn")
    assert item["summary"]["ready"] == 3 and item["summary"]["missing"] == 2
    # The player names the episode and can offer the next one (Continue watching opens it without the show).
    shown = client.get(f"/api/media/{_media(client)[CH_FILES[1]]}/display").json()
    assert (shown["title_id"], shown["season"], shown["episode"]) == (KESTRELYN, 1, 2)


# --------------------------------------------------------------------------- specials numbered differently
def _halfway() -> Title:
    return Title(id=HALFWAY, kind="series", title="Mr Halfway", episodes=[
        Episode(season=0, episode=2, title="The Visitor"), Episode(season=0, episode=3, title="Episode 3"),
        Episode(season=1, episode=1, title="The First Job")])


def test_a_special_is_matched_to_the_catalogs_special_by_its_title() -> None:
    title = _halfway()
    assert catalog_episodes(title, 0, [1], INB_FILES[0]) == [2]
    assert catalog_episodes(title, 0, [2], "Show - S00E02 - Something Else.mkv") == [2]  # no title: keep the number
    assert catalog_episodes(title, 0, [9], "Show - S00E09 - Episode 3.mkv") == [9]  # a generic title is no evidence
    assert catalog_episodes(title, 1, [5], "Show - S01E05 - The First Job.mkv") == [5]  # regular seasons: as named
    assert catalog_episodes(title, 0, [1, 2], "Show - S00E01-E02 - The Visitor.mkv") == [1, 2]
    two = title.model_copy(update={"episodes": [*title.episodes, Episode(season=0, episode=4, title="Visitor")]})
    assert catalog_episodes(two, 0, [1], "Show - S00E01 - The Visitor.mkv") == [1]  # both match: unsure, unchanged


def test_the_library_special_is_listed_as_the_catalogs_special(net) -> None:
    client = net.client
    special = next(m for m in _local(client, HALFWAY) if m["season"] == 0)
    assert special["episodes"] == [2]  # S00E02 in the catalog; was [1], which the episode list never showed
    inventory = client.get(f"/api/library/series/{HALFWAY}/episodes").json()["episodes"]
    assert next(e for e in inventory if (e["season"], e["episode"]) == (0, 2))["status"] == "ready"
    files = next(i for i in client.get("/api/library", params={"kind": "series"}).json()["items"]
                 if i["name"] == "Mr Halfway")["files"]
    assert [f["episodes"] for f in files if f["season"] == 0] == [[2]]
    # "Find another copy" on that file asks for the catalog's number, which the round-5 check allows.
    res = client.get(f"/api/entertainment/releases/series/{HALFWAY}", params={"season": 0, "episode": 2, "wait": 0})
    assert res.status_code == 200


# --------------------------------------------------------------------------- when each episode was played
def test_availability_says_when_each_episode_was_played_and_what_was_hidden(net) -> None:
    client = net.client
    ids = _media(client)
    now = time.time()
    e1, e2 = ids[INB_FILES[1].rsplit("/", 1)[-1]], ids[INB_FILES[2].rsplit("/", 1)[-1]]
    assert client.put(f"/api/playback/{e1}", json={"position": 1450, "duration": 1571, "observed_at": now - 600}
                      ).status_code == 204
    assert client.put(f"/api/playback/{e2}", json={"position": 1400, "duration": 1500, "observed_at": now - 60}
                      ).status_code == 204
    assert client.delete(f"/api/playback/{e1}").status_code == 204  # hidden from Continue watching
    local = {m["media"]["id"]: m for m in _local(client, HALFWAY)}
    assert local[e1]["hidden"] is True and local[e2]["hidden"] is False
    assert abs(local[e1]["played_at"] - (now - 600)) < 2 and abs(local[e2]["played_at"] - (now - 60)) < 2
    unplayed = next(m for m in local.values() if m["season"] == 0)
    assert (unplayed["played_at"], unplayed["hidden"], unplayed["position"]) == (0, False, 0)
    quick = client.get(f"/api/entertainment/availability/series/{HALFWAY}", params={"library": "true"}).json()
    assert {m["media"]["id"]: m["played_at"] for m in quick["local"]}[e2] == local[e2]["played_at"]


# --------------------------------------------------------------------------- the round-5 episode check
def test_every_episode_the_sheet_lists_passes_the_lookup_check(net) -> None:
    """The title sheet's episode list and the releases check read the same cached catalog entry, specials included."""
    client = net.client
    for identity in (KESTRELYN, HALFWAY):
        title = client.get(f"/api/entertainment/title/series/{identity}").json()
        assert title["episodes"]
        for ep in title["episodes"]:
            res = client.get(f"/api/entertainment/releases/series/{identity}",
                             params={"season": ep["season"], "episode": ep["episode"], "wait": 0, "prefetch": "true"})
            assert res.status_code == 200, (identity, ep["season"], ep["episode"])


def test_an_episode_added_after_the_cache_is_allowed_once_the_catalog_lists_it(net, upstream) -> None:
    """A stale entry is answered at once and refetched (stale-while-revalidate): the new episode is refused only
    until the refetch lands, and the title sheet can't show it before then either."""
    client = net.client
    state = client.app.state.cs
    url = f"/api/entertainment/releases/series/{HALFWAY}"
    ask = {"season": 1, "episode": 4, "wait": 0, "prefetch": "true"}
    assert client.get(url, params=ask).status_code == 422  # not aired yet when the catalog was read
    upstream.routes[f"v3-cinemeta.strem.io/meta/series/{HALFWAY}.json"] = lambda r: httpx.Response(
        200, json=_halfway_meta(extra=(4,)))
    with state.db.connect() as conn:  # a day later (the admin's own row too: PT-88, a member reads its own)
        path = f"/meta/series/{HALFWAY}.json"
        conn.execute("UPDATE entertainment_cache SET fetched_at = fetched_at - 90000 WHERE key IN (?, ?)",
                     (path, member_key("admin", path)))
    deadline = time.monotonic() + 5
    shown = []
    while time.monotonic() < deadline:
        shown = client.get(f"/api/entertainment/title/series/{HALFWAY}").json()["episodes"]
        if any(e["season"] == 1 and e["episode"] == 4 for e in shown):
            break
        time.sleep(0.05)
    assert any(e["season"] == 1 and e["episode"] == 4 for e in shown)
    assert client.get(url, params=ask).status_code == 200
