"""Day 34, blind-test findings ("find a film you already own", the day-33 blind test; docs/PLAY-NOW.md
"Day 34: find what you own"). A freely licensed film ("Sintel") sat in the library and search lost it:

- the catalog respelled "Sintel" to "Intel" (nothing named Sintel there, so the respell ran), over a library title;
- the title index knows only library titles that have a catalog id, so a film the catalog can't find was in no
  suggestion, and search listed it last;
- its card was a grey box: the catalog has no search hit for it, so the library never found its poster and plot.

A fake Cinemeta and a fake qBittorrent; nothing is downloaded."""

from __future__ import annotations

import httpx
import pytest

from app import freefilms
from app.routers import library
from tests.test_accounts import create, member

pytestmark = pytest.mark.usefixtures("fixture_account_cost")


@pytest.fixture
def lookups_answer_the_read(monkeypatch):
    """The tests below are about WHICH title a film's lookup finds, not about the read's 1 s budget for it (Day 28,
    ``LIBRARY_TITLE_SECONDS``, test_d28_catalog_wait.py). Within that budget a loaded host left the lookup out and
    the read showed the file's name (CI 6270, ``title`` None): the read now waits for the fake catalog's answer, which
    comes in milliseconds, and returns as soon as it is in."""
    monkeypatch.setattr(library, "LIBRARY_TITLE_SECONDS", 60.0)

SINTEL = {"id": "tt1727587", "name": "Sintel", "year": "2010", "releaseInfo": "2010",
          "poster": "https://images.metahub.space/poster/small/tt1727587/img",
          "description": "A girl searches for a baby dragon she calls Scales."}
# What Cinemeta really answers for "Sintel": no Sintel (it holds no short films), a film a letter away, and a show with
# the word "Intel" in its name that the respell then took for the fix (the movie group matched its letter-off name, the
# TV group had nothing named like it, so it was the TV group that was respelled).
FILM_NEAR = [{"id": "tt30094508", "name": "SinÉl", "releaseInfo": "2024"}]
SHOW_NEAR = [{"id": "tt2642226", "name": "Cranium Intel", "releaseInfo": "2016"}]
INTEL_SHOW = [{"id": "tt0000999", "name": "Intel Inside", "releaseInfo": "2001"}]


def _cinemeta(upstream) -> None:
    def search(name: str, kind: str, metas: list[dict]) -> None:
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search={name}.json"] = (
            lambda r, metas=metas: httpx.Response(200, json={"metas": metas}))

    for spelling in ("Sintel", "sintel"):
        search(spelling, "movie", FILM_NEAR)
        search(spelling, "series", SHOW_NEAR)
    for spelling in ("Intel", "intel"):
        search(spelling, "movie", [])
        search(spelling, "series", INTEL_SHOW)
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1727587.json"] = lambda r: httpx.Response(200, json={"meta": SINTEL})


def _own(client, media_root, name: str = "Sintel.2010.1080p.mkv"):
    (media_root / name).write_bytes(b"video")
    state = client.app.state.cs
    state.indexer.scan()
    return state


def test_d34_a_query_that_names_a_library_title_is_never_respelled(authed, media_root, upstream):
    """Before: the TV group's ``corrected`` was "Intel", and the page said "Showing results for “Intel”" over it."""
    _cinemeta(upstream)
    _own(authed, media_root)
    for kind in ("movie", "series"):
        page = authed.get("/api/entertainment/catalog", params={"kind": kind, "q": "Sintel"}).json()
        assert not page["corrected"], f"{kind}: respelled over a title in the library: {page['corrected']!r}"


def test_d34_guard_a_typo_of_no_library_title_is_still_respelled(authed, media_root, upstream):
    """Guard (passes before too): the respell still helps a typo that names nothing the NAS holds."""
    _cinemeta(upstream)
    _own(authed, media_root, "Another.Film.2011.mkv")
    page = authed.get("/api/entertainment/catalog", params={"kind": "series", "q": "Sintel"}).json()
    assert page["corrected"] == "Intel"


def test_d34_suggestions_list_an_owned_title_the_catalog_never_matched(authed, media_root, upstream):
    """The local index holds only titles with a catalog id; the owned film has none. Before: ``library`` was []."""
    _cinemeta(upstream)
    _own(authed, media_root, "Sintel.mkv")  # no year, no catalog hit: a film only its file names
    authed.get("/api/library")  # the Library read teaches the index (Home makes it on every visit)
    got = authed.get("/api/entertainment/suggest", params={"q": "sint"}).json()
    assert [(i["name"], i["kind"]) for i in got["library"]] == [("Sintel", "movie")], got
    assert got["library"][0]["ready"] is True
    assert authed.get("/api/entertainment/suggest", params={"q": "zzz"}).json()["library"] == []


def test_d34_an_owned_title_is_one_to_every_account_that_may_see_the_library(authed, media_root, upstream):
    """Member A/B (rule 9): a download still coming is no library title (PT-13), and an unmatched owned film is
    listed for a member as for the administrator, both through the Library listing's own rule."""
    create(authed)
    rowan = member(authed)
    _cinemeta(upstream)
    _own(authed, media_root, "Sintel.mkv")
    rowan.get("/api/library")
    assert [i["name"] for i in rowan.get("/api/entertainment/suggest", params={"q": "sintel"}).json()["library"]] == ["Sintel"]


@pytest.mark.usefixtures("lookups_answer_the_read")
def test_d34_a_library_film_of_the_free_list_gets_its_poster_and_plot(authed, media_root, upstream):
    """The free-films list names Sintel (Cinemeta's /meta has it; its search doesn't). Before: ``title`` was None,
    so the card was a grey box with no plot."""
    _cinemeta(upstream)
    assert any(f.imdb == "tt1727587" for f in freefilms.FILMS), "guard: the list names it"
    _own(authed, media_root, "Sintel.2010.1080p.mkv")
    items = authed.get("/api/library", params={"q": "sintel"}).json()["items"]
    assert [i["name"] for i in items] == ["Sintel"]
    title = items[0]["title"]
    assert title and title["id"] == "tt1727587" and title["poster"] and "dragon" in title["description"], items[0]


# Review of #473 (round 2).
NOTLD_SEARCH = [{"id": "tt0063350", "name": "Night of the Living Dead", "releaseInfo": "1968"},
                {"id": "tt0100258", "name": "Night of the Living Dead", "releaseInfo": "1990"}]
NOTLD = {"id": "tt0063350", "name": "Night of the Living Dead", "year": "1968", "releaseInfo": "1968",
         "description": "The 1968 film.", "poster": "https://images.metahub.space/poster/small/tt0063350/img"}


@pytest.mark.usefixtures("lookups_answer_the_read")
def test_d34_a_yearless_namesake_of_a_free_film_is_not_pinned_to_it(authed, media_root, upstream):
    """M1: a file named like a free-list film with no year may be the remake (1990). Before: pinned to the 1968 film
    (its poster, plot and Play target), and stored so. After: no title, its named tile."""
    for spelling in ("Night of the Living Dead", "night of the living dead"):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/movie/top/search={spelling}.json"] = (
            lambda r: httpx.Response(200, json={"metas": NOTLD_SEARCH}))
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt0063350.json"] = lambda r: httpx.Response(200, json={"meta": NOTLD})
    _own(authed, media_root, "Night of the Living Dead.mkv")
    items = authed.get("/api/library", params={"q": "living dead"}).json()["items"]
    assert [(i["name"], i["title"]) for i in items] == [("Night of the Living Dead", None)], items


def test_d34_an_adult_file_name_is_never_suggested(authed, media_root, upstream):
    """M2: a name the catalog has no entry for passes no is_adult; the name rule must keep it out of the index (and the
    Library item says so, for Home's row). A synthetic name with the release marker, never a real title."""
    create(authed)
    rowan = member(authed)
    _cinemeta(upstream)
    _own(authed, media_root, "Quiet.Harbour.XXX.2010.mkv")
    item = next(i for i in authed.get("/api/library").json()["items"] if "Harbour" in i["name"])
    for who in (authed, rowan):
        assert who.get("/api/entertainment/suggest", params={"q": "quiet harb"}).json()["library"] == []
    assert item.get("adult") is True and item["title"] is None


def test_d34_the_free_list_waits_out_a_cinemeta_failure(authed, media_root, upstream):
    """Low: an unanswered /meta lookup backs off like the search's, so a Cinemeta outage doesn't add LOOKUP_WAIT to
    every Library read. Before: asked again on the next read."""
    _cinemeta(upstream)
    asked = []
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt1727587.json"] = lambda r: asked.append(1) or httpx.Response(503)
    _own(authed, media_root, "Sintel.2010.1080p.mkv")
    for _ in range(2):
        items = authed.get("/api/library", params={"q": "sintel"}).json()["items"]
        assert [(i["name"], i["title"]) for i in items] == [("Sintel", None)], items
    assert len(asked) == 1, f"/meta asked {len(asked)} times"


# Review of #473 (round 3): the cleaned name ends at the year, so a marker after it went unread. Synthetic names only.
def _suggests(who, q: str) -> list[str]:
    return [i["name"] for i in who.get("/api/entertainment/suggest", params={"q": q}).json()["library"]]


def test_d34_an_adult_marker_after_the_year_is_still_read(authed, media_root, upstream):
    """Before: "Quiet.Harbour.2010.XXX…" read "Quiet Harbour", unflagged, in a member's suggestions and Home."""
    create(authed)
    rowan = member(authed)
    _cinemeta(upstream)
    _own(authed, media_root, "Quiet.Harbour.2010.XXX.1080p.mkv")
    item = next(i for i in authed.get("/api/library").json()["items"] if "Harbour" in i["name"])
    for who in (authed, rowan):
        assert _suggests(who, "quiet harb") == []
    assert item["adult"] is True


def test_d34_a_marker_word_after_the_year_is_still_read(authed, media_root, upstream):
    """The same with a marker word after the year, in a folder of its own (the file plainly named)."""
    create(authed)
    rowan = member(authed)
    _cinemeta(upstream)
    (media_root / "Still.Lantern.2011.SiteRip.720p").mkdir()
    _own(authed, media_root, "Still.Lantern.2011.SiteRip.720p/Still.Lantern.2011.mkv")
    item = next(i for i in authed.get("/api/library").json()["items"] if "Lantern" in i["name"])
    for who in (authed, rowan):
        assert _suggests(who, "still lant") == []
    assert item["adult"] is True


def test_d34_a_member_never_gets_a_flagged_name_but_the_administrator_does(authed, media_root, upstream):
    """Lead decision (round 3): the family-safe rule on every page. A member's Library page and search's "In your
    library" group (both /api/library, the second with ?q=) skip it; the administrator, whose files they are, sees it."""
    create(authed)
    rowan = member(authed)
    _cinemeta(upstream)
    _own(authed, media_root, "Quiet.Harbour.XXX.2010.mkv")
    _own(authed, media_root, "Another.Film.2011.mkv")
    for params in ({}, {"q": "quiet harbour"}):
        mine = [i["name"] for i in rowan.get("/api/library", params=params).json()["items"]]
        assert not any("Harbour" in n for n in mine), (params, mine)
        assert any("Harbour" in i["name"] for i in authed.get("/api/library", params=params).json()["items"]), params
    page, everything = rowan.get("/api/library").json(), authed.get("/api/library").json()
    assert page["total"] == everything["total"] - 1 and page["stats"]["movies"] == everything["stats"]["movies"] - 1
