"""Family-safe sources (docs/FAMILY-SAFE.md): adult releases from the indexers and the local index (Bitmagnet) never
reach a person unless an administrator turns "Show adult results" on, and never a member.

Every adult fixture here is a synthetic name: an ordinary film's name with a marker, or a classification alone.
"""

from __future__ import annotations

import logging
from typing import Any

import httpx
import pytest

from app import family
from app.providers.catalog import CatalogConfig, CatalogProvider
from tests.helpers import screen
from tests.test_local_index import LOCAL, URL, make_net

# (name, seeders, Torznab category attr, the <category> element: Bitmagnet's content type)
ORDINARY = [
    ("Inception.2010.1080p.BluRay.x264-GRP", 40, "2000", "movie"),
    ("Inception.2010.720p.BluRay.x264-GRP", 20, "2000", "movie"),
]
ADULT = [
    # Bitmagnet's own classification: it files adult under 8000 with <category>xxx</category> (production, 12-04)
    ("Inception.2010.2160p.UHD.BluRay.x265-FIXA", 99, "8000", "xxx"),
    # mislabelled as a film, the name says it
    ("Inception.2010.XXX.1080p.WEB-FIXB", 95, "2000", "movie"),
    # Torznab's XXX group (Jackett, Prowlarr, Rackett)
    ("Inception.2010.1080p.WEB-FIXC", 90, "6040", "6040"),
]
FIXES = {"FIXA", "FIXB", "FIXC"}
# Bitmagnet couldn't classify it (8000, "Unknown"): not adult by any sign, but adult releases it missed land there
UNSURE = ("Inception.2010.1080p.WEB.H264-FIXU", 50, "8000", "Unknown")


def _feed(items: list[tuple[str, int, str, str]], imdb: str = "1375666") -> str:
    body = ""
    for title, seeders, category, element in items:
        digest = format(abs(hash(title)) % 16**40, "040x")
        body += (
            f"<item><title>{title}</title><guid>{digest}</guid><size>{2 * 2**30}</size><category>{element}</category>"
            f'<enclosure url="magnet:?xt=urn:btih:{digest}" type="application/x-bittorrent;x-scheme-handler/magnet"/>'
            f'<torznab:attr name="category" value="{category}"/><torznab:attr name="seeders" value="{seeders}"/>'
            f'<torznab:attr name="infohash" value="{digest}"/><torznab:attr name="imdb" value="{imdb}"/></item>'
        )
    return f'<rss xmlns:torznab="http://torznab.com/schemas/2015/feed"><channel>{body}</channel></rss>'


@pytest.fixture
def net(make_client, settings, upstream):
    n = make_net(make_client, settings, upstream)
    asked: list[dict[str, str]] = []

    def local(request: httpx.Request) -> httpx.Response:
        asked.append(dict(request.url.params))
        return httpx.Response(200, text=_feed([*ORDINARY, *ADULT, UNSURE]))

    upstream.routes[LOCAL] = local
    n.local_asked = asked  # type: ignore[attr-defined]
    return n


def _member(client: Any, name: str = "member-a") -> Any:
    assert client.post("/api/admin/accounts", json={"username": name, "password": "member-password-1"}).status_code == 201
    other = screen(client)
    resp = other.post("/api/auth/login", json={"username": name, "password": "member-password-1"})
    assert resp.status_code == 200, resp.text
    other.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return other


def _fixes(text: str) -> set[str]:
    return {f for f in FIXES if f in text}


# ------------------------------------------------------------------ the name rule: narrow, over a corpus

# Ordinary films and shows as release names write them. None may be taken for adult.
NORMAL_CORPUS = [
    # #419 review (merge desk): the *xXx* film behind a tag or site prefix (releases._clean_name drops those), and
    # the lead's list
    "[YTS.MX] XXX 2002 1080p BluRay", "www.UIndex.org - XXX 2002 1080p BluRay x264", "[TGx] XXX.State.of.the.Union.2005",
    "Sexy.Beast.2000.1080p.BluRay", "Striptease.1996.720p.WEB", "Adult.Swim.Yule.Log.2022", "Babes.in.Toyland.1961",
    "Sex.Education.S01E01.1080p.NF.WEB-DL.DDP5.1.x264-GRP",
    "Sex.Education.S04.COMPLETE.720p.WEBRip.x264-GRP",
    "Basic.Instinct.1992.Directors.Cut.1080p.BluRay.x264-GRP",
    "Basic Instinct 2 2006 UNRATED 720p BluRay",
    "The.Girl.with.the.Dragon.Tattoo.2011.1080p.BluRay.x264-GRP",
    "The Girl with the Dragon Tattoo (2009) [1080p] [BluRay]",
    "XXX.2002.1080p.BluRay.x264-GRP",
    "xXx.2002.REMASTERED.720p.BluRay",
    "xXx.Return.of.Xander.Cage.2017.1080p.BluRay.x264-GRP",
    "XXX.State.of.the.Union.2005.720p.BluRay.x264-GRP",
    "The.XXX.Trilogy.1080p.BluRay",
    "Sex.and.the.City.S01E01.1080p.WEB-DL",
    "Masters.of.Sex.S02E03.720p.HDTV.x264-GRP",
    "Sex.Tape.2014.1080p.BluRay.x264-GRP",
    "Euphoria.US.S02E01.1080p.WEB.H264-GRP",
    "Big.Mouth.S05E01.1080p.NF.WEB-DL",
    "Fifty.Shades.of.Grey.2015.UNRATED.1080p.BluRay",
    "Eyes.Wide.Shut.1999.1080p.BluRay.x264-GRP",
    "Showgirls.1995.720p.BluRay.x264-GRP",
    "Boogie.Nights.1997.1080p.BluRay.x264-GRP",
    "Lovelace.2013.1080p.BluRay.x264-GRP",
    "Inside.Deep.Throat.2005.DVDRip.XviD-GRP",
    "Nymphomaniac.Vol.I.2013.1080p.BluRay",
    "Blue.Is.the.Warmest.Colour.2013.1080p.BluRay",
    "The.Naked.Director.S01E01.1080p.NF.WEB-DL",
    "The.Naked.Gun.1988.1080p.BluRay.x264-GRP",
    "Hustlers.2019.1080p.BluRay.x264-GRP",
    "The.Hustler.1961.1080p.BluRay.x264-GRP",
    "Wicked.2024.1080p.WEB-DL.DDP5.1.Atmos.H.264-GRP",
    "Vixen.S01E01.720p.WEB-DL",
    "Babes.2024.1080p.WEB-DL.DDP5.1.H.264-GRP",
    "The.Penthouse.War.in.Life.S01E01.1080p.WEB-DL",
    "Saving.Private.Ryan.1998.1080p.BluRay.x264-GRP",
    "Evil.Angel.2009.DVDRip.XviD-GRP",
    "Playboy.Murder.S01E01.720p.WEB",
    "American.Pie.1999.UNRATED.1080p.BluRay.x264-GRP",
    "Superbad.2007.EXTENDED.1080p.BluRay.x264-GRP",
    "Hot.Tub.Time.Machine.2010.1080p.BluRay",
    "Teen.Wolf.S01E01.1080p.BluRay.x264-GRP",
    "Teen.Titans.Go.S01E01.720p.WEB-DL",
    "Pleasure.2021.1080p.WEB-DL",
    "Porno.2019.1080p.WEB-DL.DD5.1.H264-GRP",
    "Pornocracy.2017.720p.WEB",
    "The.Daily.Show.2023.05.12.Guest.720p.WEB.h264-GRP",
    "Jeopardy.2024.03.01.1080p.WEB.h264-GRP",
    "Late.Night.with.Seth.Meyers.2023.10.11.720p.WEB",
    "Apollo.13.1995.1080p.BluRay.x264-GRP",
    "Ocean's.Eleven.2001.1080p.BluRay",
    "Glass.Meridian.2049.2017.2160p.UHD.BluRay.x265-GRP",
    "Barbie.2023.1080p.WEB-DL.DDP5.1.Atmos.H.264-GRP",
    "Oppenheimer.2023.IMAX.2160p.WEB-DL",
    "Frozen.II.2019.1080p.BluRay.x264-GRP",
    "Bluey.S03E01.1080p.WEB.h264-GRP",
    "Paw.Patrol.S01E01.720p.WEB",
    "Spirited.Away.2001.JAPANESE.1080p.BluRay.x264-GRP",
    "Your.Name.2016.JAPANESE.1080p.BluRay",
    "Attack.on.Titan.S04E28.1080p.WEB.H264-GRP",
    "Javier.Bardem.Documentary.2020.720p.WEB",
    "Breaking.Bad.S05E14.Ozymandias.1080p.BluRay",
    "The.Office.US.S02E01.1080p.WEB-DL",
    "Harbor.Lights.1994.1080p.BluRay.x264-GRP",
    "Mad.Max.Fury.Road.2015.1080p.BluRay",
    "The.Lord.of.the.Rings.The.Fellowship.of.the.Ring.2001.EXTENDED.1080p.BluRay",
    "Bridgerton.S01E01.1080p.NF.WEB-DL",
    "Crown.of.Embers.S01E01.1080p.BluRay.x264-GRP",
    "Normal.People.S01E01.1080p.WEB",
    "Shameless.US.S01E01.720p.BluRay",
    "Californication.S01E01.720p.BluRay",
    "Magic.Mike.2012.1080p.BluRay",
    "Dirty.Dancing.1987.1080p.BluRay",
    "Showtime.2002.1080p.BluRay",
    "Twister.1996.1080p.BluRay.x264-GRP",
    "Spice.World.1997.DVDRip",
    "Brass.Eye.S01E01.DVDRip",
    "Deadpool.2016.1080p.BluRay.x264-GRP",
    "The.Wolf.of.Wall.Street.2013.1080p.BluRay",
    "Red.Shoe.Diaries.S01E01.DVDRip",
    "Emmanuelle.2024.1080p.WEB-DL",
    "Poor.Things.2023.1080p.WEB-DL",
    "Kink.2013.Documentary.720p.WEB",
    "Hentaigana.Calligraphy.Lesson.720p",
    "Tushar.Kapoor.Interview.720p",
]

# Synthetic names with the markers adult releases carry: each must be caught by the name alone.
MARKED_CORPUS = [
    "[Group] Synthetic.Name.XXX.1080p", "www.example.org - Synthetic.Name.XXX.720p",  # a prefix never hides the mark
    "Synthetic.Name.XXX.1080p.MP4-GRP",
    "Synthetic Name XXX 720p",
    "Brazzers.23.05.12.Synthetic.Name.1080p",
    "Studioname.24.01.31.Synthetic.Name.720p",
    "RealityKings Synthetic Name 1080p",
    "Synthetic.Name.Tushy.1080p",
    "[OnlyFans] Synthetic Name 2023",
    "Synthetic Name Pornhub 1080p",
    "Synthetic Name Hentai Episode 1",
    "FC2-PPV-1234567 Synthetic",
    "Synthetic Name JAV Uncensored",
    "Synthetic Movie XXX Parody",
    "Synthetic.Name.Porn.Parody.720p",
    "TeamSkeet.Synthetic.Name.SiteRip",
]


@pytest.mark.parametrize("name", NORMAL_CORPUS)
def test_ordinary_film_and_show_names_are_never_taken_for_adult(name):
    assert family.adult_name(name) is False
    assert family.adult(name, ["2000", "movie", "5000", "tv_show", "8000", "Unknown"]) is False


@pytest.mark.parametrize("name", MARKED_CORPUS)
def test_names_marked_adult_are_caught(name):
    assert family.adult_name(name) is True


def test_categories_and_classifications():
    for said in ("6000", "6045", "6999", "xxx", "XXX", "Adult", " xxx "):
        assert family.adult_category(said), said
    for said in ("2000", "5000", "7000", "8000", "5999", "7000", "movie", "tv_show", "Unknown", "", "６０００", "60000"):
        assert not family.adult_category(said), said
    for cats in (["8000", "Unknown"], ["8000"], [], ["8010", "other"], [""]):
        assert family.unclassified(cats), cats
    for cats in (["2000", "movie"], ["5000", "tv_show"], ["8000", "xxx"], ["3000", "music"], ["Unknown", "2000"]):
        assert not family.unclassified(cats), cats


# ------------------------------------------------------------------ at the source adapter


@pytest.fixture
def source(make_client, settings, upstream) -> tuple[Any, CatalogProvider]:
    """A Torznab source answering ORDINARY and ADULT. Made in a fixture: a client made in a test's body takes the root
    log handler from caplog (app/logging_setup.py)."""
    client = make_client(settings)
    upstream.routes["index.example/api"] = lambda r: httpx.Response(200, text=_feed([*ORDINARY, *ADULT]))
    return client, CatalogProvider(client.app.state.cs.http, CatalogConfig(id="catalog_test", name="Test",
                                                                          url="http://index.example/api"))


def test_a_source_marks_adult_results_and_find_never_returns_one(source, caplog):
    client, provider = source
    caplog.set_level(logging.INFO, logger="app.family")
    found = client.portal.call(provider.find, {"t": "movie", "imdbid": "tt1375666"})
    assert sorted(r.title for r, _ in found) == sorted(t for t, *_ in ORDINARY)
    logged = [r for r in caplog.records if r.getMessage() == "adult results filtered"]
    assert logged and logged[-1].filtered == len(ADULT)
    assert not any(_fixes(r.getMessage() + str(r.__dict__)) for r in caplog.records), "a count, never a name"


def test_a_typed_search_leaves_adult_out_before_tokens_unless_allowed(source):
    client, provider = source
    page = client.portal.call(lambda: provider.search("Inception", media_type=None, page=1, page_size=24))
    assert {r.title for r in page.results} == {t for t, *_ in ORDINARY}
    assert sum(len(refs) for refs in provider.download_refs.values()) == 0  # same-origin links only: none here
    shown = client.portal.call(lambda: provider.search("Inception", media_type=None, page=1, page_size=24,
                                                       adult=True))
    assert len(shown.results) == len(ORDINARY) + len(ADULT)
    assert all("adult" not in r.model_dump() for r in shown.results), "the mark never reaches a client"


def test_an_imported_magnet_list_leaves_marked_names_out(make_client, settings):
    client = make_client(settings)
    digest = "a" * 40
    magnets = [f"magnet:?xt=urn:btih:{digest}&dn=Synthetic.Name.XXX.1080p",
               f"magnet:?xt=urn:btih:{'b' * 40}&dn=Synthetic.Name.1080p"]
    provider = CatalogProvider(client.app.state.cs.http, CatalogConfig(id="catalog_list", name="List", magnets=magnets))
    page = client.portal.call(lambda: provider.search("Synthetic", media_type=None, page=1, page_size=24))
    assert [r.title for r in page.results] == ["Synthetic.Name.1080p"]


# ------------------------------------------------------------------ the routes


def test_typed_search_never_shows_adult_results_by_default(net):
    """Fail-before: Bitmagnet's "xxx" (8000) and a mislabelled name both reached Sources search."""
    data = net.client.get("/api/search", params={"q": "Inception"}).json()
    assert data["scope"] == "local"
    assert {r["title"] for r in data["results"]} == {t for t, *_ in ORDINARY}
    assert not _fixes(str(data)) and "FIXU" not in str(data)


def test_unclassified_local_items_stay_out_of_an_untyped_search_unless_allowed(net):
    """Day 32 (lead): Bitmagnet's "Unknown" items (8000) are left out of a search without a media type; with "Show
    adult results" on, the administrator sees them. A search for films (cat 2000/5000) is unaffected by this rule."""
    client = net.client
    assert "FIXU" not in str(client.get("/api/search", params={"q": "Inception"}).json())
    typed = client.get("/api/search", params={"q": "Inception", "media_type": "video"}).json()
    assert "FIXU" in str(typed), "only untyped searches drop it (Bitmagnet sends Unknown only to those)"
    assert client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
    shown = client.get("/api/search", params={"q": "Inception 2010"}).json()
    assert "FIXU" in str(shown) and _fixes(str(shown)) == FIXES
    assert all("unclassified" not in r for r in shown["results"]), "the mark never reaches a client"


def test_raw_source_search_is_admin_only(net):
    """Day 32 (lead): /api/search is the administrator's (Connections, "Search manually"); a member gets 403."""
    member = _member(net.client)
    for params in ({"q": "Inception"}, {"q": "Inception", "scope": "public"}, {"q": "x", "provider": "catalog_agg"}):
        assert member.get("/api/search", params=params).status_code == 403
    assert net.client.get("/api/search", params={"q": "Inception"}).status_code == 200


def test_the_setting_is_admin_only_csrf_and_off_by_default(net):
    client = net.client
    assert client.get("/api/admin/family").json()["show_adult"] is False
    member = _member(client)
    assert member.get("/api/admin/family").status_code == 403
    assert member.put("/api/admin/family", json={"show_adult": True}).status_code == 403
    token = client.headers.pop("X-CSRF-Token")
    assert client.put("/api/admin/family", json={"show_adult": True}).status_code == 403
    client.headers["X-CSRF-Token"] = token
    assert client.get("/api/admin/family").json()["show_adult"] is False
    answer = client.put("/api/admin/family", json={"show_adult": True})
    assert answer.status_code == 200 and answer.json()["show_adult"] is True
    with client.app.state.cs.db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM audit WHERE action='family.show_adult'").fetchone()[0] == 1


def test_an_admin_who_turned_it_on_sees_them_in_sources_search(net):
    client = net.client
    assert client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
    data = client.get("/api/search", params={"q": "Inception 2010"}).json()
    assert _fixes(str(data)) == FIXES
    assert all("adult" not in r for r in data["results"])
    assert client.put("/api/admin/family", json={"show_adult": False}).status_code == 200
    again = client.get("/api/search", params={"q": "Inception 2010"}).json()  # the same (cached) local answer
    assert not _fixes(str(again))


def test_members_never_see_adult_results_even_on(net):
    """Member A/B: an administrator's "Show adult results" never reaches a member's search, version list or play."""
    client = net.client
    member = _member(client)
    for show in (False, True):
        assert show is False or client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
        assert member.get("/api/search", params={"q": "Inception"}).status_code == 403  # day 32: the admin's alone
        versions = member.get(URL, params={"wait": 5, "order": True, "refresh": show}).json()
        assert versions["choices"] and not _fixes(str(versions))


def test_version_list_and_get_and_play_never_take_an_adult_copy(net):
    """Fail-before: the best-shared copies were adult (99 and 95 seeders): Recommended and Get & play's first pick."""
    client = net.client
    for show in (False, True):  # even an administrator who turned it on: a catalog title is never adult
        assert show is False or client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
        data = client.get(URL, params={"wait": 5, "order": True, "refresh": True}).json()
        assert data["choices"], data
        assert not _fixes(str(data)), "not a choice, a pick, or a 'Different titles' example"
        assert data["play_order"] and all(not _fixes(c["title"]) for c in data["play_order"])


def test_adds_by_an_adult_name_are_refused_unless_an_admin_allowed_them(net, fake_qbit):
    client = net.client
    member = _member(client)
    link = f"magnet:?xt=urn:btih:{'c' * 40}&dn=Synthetic.Name.XXX.1080p"
    body = {"magnet": link, "attest_rights": True}
    for who in (member, client):
        refused = who.post("/api/torrents/magnet", json=body)
        assert refused.status_code == 422 and "adult" in refused.json()["detail"]
        result = who.post("/api/torrents/from-result", json={"provider": "catalog_agg", "magnet_url":
                           f"magnet:?xt=urn:btih:{'d' * 40}", "title": "Synthetic.Name.XXX.1080p",
                           "attest_rights": True})
        assert result.status_code == 422
    assert fake_qbit.added == []
    assert client.put("/api/admin/family", json={"show_adult": True}).status_code == 200
    assert member.post("/api/torrents/magnet", json=body).status_code == 422, "never a member"
    assert client.post("/api/torrents/magnet", json=body).status_code == 201
    ordinary = {"magnet": f"magnet:?xt=urn:btih:{'e' * 40}&dn=Synthetic.Film.2010.1080p", "attest_rights": True}
    assert member.post("/api/torrents/magnet", json=ordinary).status_code == 201

