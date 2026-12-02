"""Day 2, episodes-catalog team (docs/EPISODES.md "Day 2", docs/CATALOG.md "Day 2"): user-team findings F2, F4, F7.

- F2: a show the catalog doesn't know ("Sandbox Show", S01E01-E03) listed its files in database order (E03, E01, E02),
  its card's Play started S01E03, and the player named no episode.
- F4: Mr Halfway's sheet said "26 episodes in your library" in its header and "27 episodes ready" under
  Availability; the 27th is the special "The Visitor". The summary now counts ready specials apart.
- F7: "teh office" listed the Danish film "Julefrokosten" third among the films that match: its search preview is
  named "The Office Party", its full metadata "Julefrokosten", and it kept the preview's prefix-match rank."""

from __future__ import annotations

import httpx

from tests.test_episodes_library import HALFWAY, net  # noqa: F401  (the fixture, with Mr Halfway's files)

SHOW = "Sandbox Show/Season 01"


def _write(media_root, name: str) -> None:
    path = media_root / SHOW / name
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_bytes(b"\x1a\x45\xdf\xa3" + b"\x00" * 64)


def _sandbox_show(client, media_root) -> dict:
    # E03 is indexed first, so the database lists it first, as in the user team's sandbox (media 78532).
    _write(media_root, "Sandbox Show S01E03.mkv")
    client.app.state.cs.indexer.scan()
    for n in (1, 2):
        _write(media_root, f"Sandbox Show S01E0{n}.mkv")
    client.app.state.cs.indexer.scan()
    return next(i for i in client.get("/api/library", params={"kind": "series"}).json()["items"]
                if i["name"] == "Sandbox Show")


# --------------------------------------------------------------------------- F2: a local-only show
def test_a_local_only_show_lists_its_files_in_episode_order(net, media_root) -> None:  # noqa: F811
    show = _sandbox_show(net.client, media_root)
    assert show["title"] is None and not show["metadata_available"]
    # Was E03, E01, E02 with no season or episode: the card's Play then started the newest file.
    assert [(f["season"], f["episodes"]) for f in show["files"]] == [(1, [1]), (1, [2]), (1, [3])]
    assert [f["media"]["rel_path"].rsplit(" ", 1)[-1] for f in show["files"]] == ["S01E01.mkv", "S01E02.mkv",
                                                                                 "S01E03.mkv"]


def test_the_player_names_the_episode_of_a_local_only_show(net, media_root) -> None:  # noqa: F811
    show = _sandbox_show(net.client, media_root)
    third = next(f for f in show["files"] if f["episodes"] == [3])
    shown = net.client.get(f"/api/media/{third['media']['id']}/display").json()
    assert (shown["title"], shown["subtitle"]) == ("Sandbox Show", "S1 E3")  # was "" (no episode); day 15: "S1 E3"
    assert shown["title_id"] is None  # nothing to look up: no next-episode offer from the catalog


def test_a_catalog_shows_files_come_in_episode_order_with_specials_last(net) -> None:  # noqa: F811
    files = next(i for i in net.client.get("/api/library", params={"kind": "series"}).json()["items"]
                 if i["name"] == "Mr Halfway")["files"]
    # The special is listed first on disk ("Specials/" sorts before "Season 1/"); it now comes after the episodes.
    assert [(f["season"], f["episodes"][:1] if f["season"] else []) for f in files] == [(1, [1]), (1, [2]), (0, [])]


# --------------------------------------------------------------------------- F4: specials counted apart
def test_the_summary_counts_ready_specials_apart_from_episodes(net) -> None:  # noqa: F811
    avail = net.client.get(f"/api/entertainment/availability/series/{HALFWAY}").json()
    assert (avail["summary"]["ready"], avail["summary"]["specials_ready"]) == (2, 1)
    item = next(i for i in net.client.get("/api/library", params={"kind": "series"}).json()["items"]
                if i["name"] == "Mr Halfway")
    assert (item["summary"]["ready"], item["summary"]["specials_ready"]) == (2, 1)


# --------------------------------------------------------------------------- F7: a renamed preview
def _office(upstream) -> None:
    def meta(identity: str, name: str, year: str, **extra: object) -> dict[str, object]:
        return {"id": identity, "imdb_id": identity, "name": name, "releaseInfo": year, "type": "movie", **extra}

    routes = upstream.routes
    # Cinemeta's previews for "the office" (production, 2026-11-21), trimmed: two films named "The Office Party".
    routes["v3-cinemeta.strem.io/catalog/movie/top/search=the office.json"] = lambda r: httpx.Response(200, json={
        "metas": [meta("tt0139786", "The Office", "1996"), meta("tt0021197", "The Office Wife", "1930"),
                  meta("tt0074724", "The Office Party", "1976"), meta("tt9114660", "The Office Mix-Up", "2020"),
                  meta("tt0284366", "The Office Party", "1976"), meta("tt0080000", "Escape the Office", "1980")]})
    full = {
        "tt0074724": meta("tt0074724", "Julefrokosten", "1976", description="A Danish office party.",
                          genres=["Comedy"], country="Denmark", popularity=0.025),
        "tt0284366": meta("tt0284366", "The Office Party", "1976", description="A British comedy.",
                          genres=["Comedy"], country="United Kingdom", popularity=0.016),
    }
    for identity, body in full.items():
        routes[f"v3-cinemeta.strem.io/meta/movie/{identity}.json"] = (
            lambda r, body=body: httpx.Response(200, json={"meta": body}))


def test_a_result_renamed_by_its_full_metadata_is_ranked_by_the_name_shown(authed, upstream) -> None:
    _office(upstream)
    items = authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "the office"}).json()["items"]
    assert [(t["title"], t["match"]) for t in items] == [
        ("The Office", "exact"), ("The Office Wife", "prefix"), ("The Office Mix-Up", "prefix"),
        ("The Office Party", "prefix"),
        ("Julefrokosten", None),  # was third, as a "prefix" match: the phone kept it among the matches
        ("Escape the Office", None),
    ]
