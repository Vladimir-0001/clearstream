"""Day 36 (docs/PARENTAL.md): official age ratings, and what a person's "Ratings allowed" level hides and refuses.

Under test: the certification TMDB gives (its type order, its country, its descriptors only when it has them, "unrated"
when no board rated), the bounded backfill in the artwork sweep, the badge on a title's sheet and idle slide, and the
level of a person ("Kids", "Older kids", "Teens", "Everything"): enforced on the server in every list and every
route that names a title, with a plain 4xx sentence for a refusal, the unrated titles hidden for a restricted person
(fail closed), only the administrator able to change a level, and the lock on switching to a person with fewer limits.
"""

from __future__ import annotations

import asyncio
import json
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app import ratings
from app.entertainment import MOVIES, SERIES
from tests.conftest import ADMIN_PASSWORD
from tests.helpers import screen
from tests.test_accounts import create, member
from tests.test_d32_remembered_accounts import household, sign_in
from tests.test_entertainment import seed

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

KIDS_FILM, TEEN_FILM, ADULT_FILM, UNRATED_FILM = MOVIES[0], MOVIES[1], MOVIES[2], MOVIES[3]
KIDS_SHOW, ADULT_SHOW = SERIES[0], SERIES[1]


def film(*rows: tuple[str, str, list[str] | None, int], country: str = "US") -> dict[str, Any]:
    """A TMDB movie's ``release_dates``: (country, certification, descriptors, type) per row."""
    results: dict[str, list[dict[str, Any]]] = {}
    for where, cert, notes, kind in rows:
        results.setdefault(where, []).append({"certification": cert, "descriptors": notes or [], "type": kind})
    return {"release_dates": {"results": [{"iso_3166_1": c, "release_dates": r} for c, r in results.items()]}}


def show(*rows: tuple[str, str, list[str] | None]) -> dict[str, Any]:
    return {"content_ratings": {"results": [{"iso_3166_1": c, "rating": r, "descriptors": d or []} for c, r, d in rows]}}


def rate(state: Any, identity: str, cert: str, *notes: str, kind: str = "movie") -> None:
    """Make ``identity`` a title with a known rating, as the sweep would have."""
    details = show(("US", cert, list(notes))) if kind == "series" else film(("US", cert, list(notes), 3))
    ratings.of(state).take(kind, identity, details)


def state_of(client: TestClient) -> Any:
    return client.app.state.cs  # type: ignore[attr-defined]


def level(admin: TestClient, username: str, value: str) -> None:
    answer = admin.patch(f"/api/admin/accounts/{username}", json={"ratings": value})
    assert answer.status_code == 204, answer.text


@pytest.fixture
def rated(authed: TestClient, upstream: Any) -> TestClient:
    """The administrator's client with Cinemeta's titles served and a few ratings known (and one title unrated)."""
    seed(upstream)
    state = state_of(authed)
    rate(state, KIDS_FILM, "G")
    rate(state, TEEN_FILM, "PG-13", "language")
    rate(state, ADULT_FILM, "R", "violence", "language")
    rate(state, KIDS_SHOW, "TV-Y7", kind="series")
    rate(state, ADULT_SHOW, "TV-MA", kind="series")
    return authed


def ids(items: list[dict[str, Any]]) -> list[str]:
    return [t["id"] for t in items]


# --- gathering the rating ---------------------------------------------------------------------------------------
def test_a_film_takes_the_countrys_theatrical_certification_and_its_own_descriptors() -> None:
    both = film(("US", "R", ["violence"], 4), ("US", "PG-13", ["language", "violence"], 3), ("GB", "15", None, 3))
    assert ratings.certification("movie", both, "US") == ("PG-13", ["language", "violence"])  # theatrical before digital
    assert ratings.certification("movie", both, "GB") == ("15", [])  # a country's own board, nothing added
    assert ratings.certification("movie", both, "DE") == ("", [])  # no board of this country: unrated, never guessed
    assert ratings.certification("movie", film(("US", " ", None, 3)), "US") == ("", [])  # blank is unrated
    assert ratings.certification("movie", {}, "US") == ("", [])


def test_a_show_takes_its_content_rating_and_a_hostile_descriptor_is_dropped() -> None:
    found = show(("US", "tv-ma", ["language", "<script>", "Language", "x" * 80, "sex & nudity"]))
    assert ratings.certification("series", found, "US") == ("TV-MA", ["language", "sex & nudity"])
    assert ratings.certification("series", show(("US", "", None)), "US") == ("", [])


def test_a_level_allows_only_rated_titles_at_or_under_it_and_everything_allows_all() -> None:
    table = ratings.TABLES["US"]
    assert [table[c] for c in ("G", "TV-Y", "PG", "TV-PG", "PG-13", "TV-14", "R", "TV-MA", "NC-17")] == [
        1, 1, 2, 2, 3, 3, 4, 4, 4]
    assert ratings.admits("kids", table["TV-Y7"]) and not ratings.admits("kids", table["PG"])
    assert ratings.admits("older", table["TV-PG"]) and not ratings.admits("older", table["PG-13"])
    assert ratings.admits("teens", table["TV-14"]) and not ratings.admits("teens", table["R"])
    assert not any(ratings.admits(lv, None) for lv in ("kids", "older", "teens"))  # unrated: never, for a level
    assert ratings.admits("all", None) and ratings.admits("all", table["NC-17"])


def test_an_unknown_certification_is_unrated_not_guessed(authed: TestClient) -> None:
    state = state_of(authed)
    ratings.of(state).take("movie", MOVIES[5], film(("US", "NR", None, 3)))  # "NR" says nothing of who may watch
    assert ratings.of(state).get(MOVIES[5]) is None and ratings.badge(state, MOVIES[5]) is None
    ratings.of(state).take("movie", MOVIES[6], film(("US", "PG", None, 3)))
    assert ratings.badge(state, MOVIES[6]) == {"cert": "PG", "notes": []}


class Tmdb:
    """The artwork sweep's TMDB, as ``Ratings.round`` asks it: find, details, a 429 when told."""

    def __init__(self, details: dict[str, Any] | None = None, limited_after: int | None = None) -> None:
        self.store = type("Store", (), {"ready": staticmethod(lambda name: True)})()
        self.finds: list[str] = []
        self.asked: list[tuple[str, int, str]] = []
        self.details_body = details if details is not None else film(("US", "PG", ["language"], 3))
        self.limited_after = limited_after

    async def find(self, kind: str, identity: str) -> int | None:
        self.finds.append(identity)
        return None if identity == "tt0000404" else int(identity[2:])

    async def details(self, kind: str, tmdb_id: int, extra: str) -> dict[str, Any] | None:
        from app.artsource import Limited

        if self.limited_after is not None and len(self.asked) >= self.limited_after:
            raise Limited
        self.asked.append((kind, tmdb_id, extra))
        return {"id": tmdb_id, **self.details_body}


def test_the_backfill_is_bounded_asks_only_what_is_due_and_stops_when_tmdb_says_slow_down(tmp_path: Any) -> None:
    found = ratings.Ratings(tmp_path / "ratings.json")
    titles = [("movie", f"tt{n:07d}") for n in range(1, 41)] + [("movie", "tt0000404")]
    first = Tmdb()
    assert asyncio.run(found.round(first, titles, limit=10)) == 10  # a few a round, never a burst
    assert len(first.asked) == 10 and all(extra == "release_dates" for _k, _i, extra in first.asked)
    assert asyncio.run(found.round(Tmdb(), titles, limit=10)) == 10  # the next round takes the next ten
    assert len([i for i in found.entries if found.entries[i]["s"] == "ok"]) == 20
    slow = Tmdb(limited_after=3)
    assert asyncio.run(found.round(slow, titles, limit=30)) == 4  # the fourth ask was the 429: the round ends there
    assert len(slow.asked) == 3
    again = Tmdb()
    asyncio.run(found.round(again, titles, limit=100))
    assert "tt0000001" not in again.finds  # already rated: not asked again for two months
    assert found.entries["tt0000404"]["s"] == "missing"  # TMDB can't match it: unrated, retried in two weeks
    fresh = ratings.Ratings(tmp_path / "ratings.json")
    fresh.load()
    assert fresh.get("tt0000001") == ("PG", ["language"]) and fresh.get("tt0000404") is None  # the file keeps them


def test_a_failed_lookup_never_replaces_a_rating_already_known(tmp_path: Any) -> None:
    found = ratings.Ratings(tmp_path / "ratings.json")
    found.take("movie", "tt0000001", film(("US", "R", None, 3)))
    found.note("tt0000001", "failed")
    assert found.get("tt0000001") == ("R", []) and found.due("tt0000001", time.time()) is False
    found.note("tt0000002", "failed")
    assert found.get("tt0000002") is None and found.due("tt0000002", time.time() + 2 * ratings.FAILED_RETRY)


def test_another_countrys_file_is_not_read(tmp_path: Any) -> None:
    path = tmp_path / "ratings.json"
    us = ratings.Ratings(path, "US")
    us.take("movie", "tt0000001", film(("US", "R", None, 3)))
    us.save()
    gb = ratings.Ratings(path, "GB")
    gb.load()
    assert gb.entries == {}  # a US "R" is not a British rating: the sweep asks again
    path.write_text(json.dumps({"v": 1, "country": "US", "ratings": {"tt0000001": {"c": "<b>", "s": "bad"}}}))
    us.entries.clear()
    us.load()
    assert us.entries == {}


# --- showing it ---------------------------------------------------------------------------------------------------
def test_a_title_sheet_carries_its_rating_and_a_title_with_none_carries_no_words(rated: TestClient) -> None:
    sheet = rated.get(f"/api/entertainment/title/movie/{TEEN_FILM}").json()
    assert (sheet["certification"], sheet["descriptors"]) == ("PG-13", ["language"])
    plain = rated.get(f"/api/entertainment/title/movie/{UNRATED_FILM}").json()
    assert (plain["certification"], plain["descriptors"]) == ("", [])  # "true words or no words"
    show_sheet = rated.get(f"/api/entertainment/title/series/{ADULT_SHOW}").json()
    assert show_sheet["certification"] == "TV-MA"


def test_a_new_rating_replaces_the_serialized_sheet_at_once(rated: TestClient) -> None:
    path = f"/api/entertainment/title/movie/{UNRATED_FILM}"
    assert rated.get(path).json()["certification"] == ""
    rate(state_of(rated), UNRATED_FILM, "PG")
    assert rated.get(path).json()["certification"] == "PG"


# --- levels: what a restricted person sees ------------------------------------------------------------------------
def test_a_levels_filtering_is_per_person(rated: TestClient) -> None:
    create(rated, "kid")
    create(rated, "teen")
    level(rated, "kid", "kids")
    level(rated, "teen", "teens")
    kid, teen = member(rated, "kid"), member(rated, "teen")
    state = state_of(rated)
    page = {"params": {"kind": "movie"}}

    everything = ids(rated.get("/api/entertainment/catalog", **page).json()["items"])
    assert {KIDS_FILM, TEEN_FILM, ADULT_FILM, UNRATED_FILM} <= set(everything)  # the administrator sees all, even unrated
    kid_sees = ids(kid.get("/api/entertainment/catalog", **page).json()["items"])
    assert kid_sees == [KIDS_FILM]  # only a rated title within the level: the unrated one is hidden too
    teen_sees = ids(teen.get("/api/entertainment/catalog", **page).json()["items"])
    assert set(teen_sees) == {KIDS_FILM, TEEN_FILM}
    assert [t["id"] for t in kid.get("/api/entertainment/catalog", params={"kind": "series"}).json()["items"]] == [KIDS_SHOW]
    assert ratings.level_of(state, "admin") == "all" and ratings.level_of(state, "kid") == "kids"


def test_the_title_page_and_what_hangs_off_it_are_refused_in_plain_words(rated: TestClient) -> None:
    create(rated, "kid")
    level(rated, "kid", "kids")
    kid = member(rated, "kid")
    assert kid.get(f"/api/entertainment/title/movie/{KIDS_FILM}").status_code == 200
    for path in (f"/api/entertainment/title/movie/{ADULT_FILM}", f"/api/entertainment/title/movie/{UNRATED_FILM}",
                 f"/api/entertainment/title/series/{ADULT_SHOW}"):
        answer = kid.get(path)
        assert answer.status_code == 403, path  # a 4xx: the app shows its words (friendlyError)
    said = kid.get(f"/api/entertainment/title/movie/{ADULT_FILM}").json()["detail"]
    assert said == "This one is rated R. Ask a grown-up to change your ratings in Settings."
    assert "no age rating" in kid.get(f"/api/entertainment/title/movie/{UNRATED_FILM}").json()["detail"]
    assert kid.get(f"/api/entertainment/releases/movie/{ADULT_FILM}").status_code == 403  # no copy to Get & play
    assert kid.get(f"/api/entertainment/availability/movie/{ADULT_FILM}").status_code in (403, 404)


def test_my_list_hides_a_title_above_the_level_and_it_returns_with_the_level(rated: TestClient) -> None:
    create(rated, "teen")
    kid = member(rated, "teen")
    for identity in (KIDS_FILM, ADULT_FILM, UNRATED_FILM):
        assert kid.put(f"/api/entertainment/watchlist/movie/{identity}").status_code == 204
    assert set(ids(kid.get("/api/entertainment/watchlist").json())) == {KIDS_FILM, ADULT_FILM, UNRATED_FILM}
    level(rated, "teen", "teens")
    assert ids(kid.get("/api/entertainment/watchlist").json()) == [KIDS_FILM]
    level(rated, "teen", "all")
    assert len(kid.get("/api/entertainment/watchlist").json()) == 3  # nothing was deleted, only not shown


def test_the_idle_screen_follows_the_level_and_shows_the_rating_only_when_known(rated: TestClient,
                                                                               monkeypatch: pytest.MonkeyPatch) -> None:
    from tests.test_d34_idle import Wired, card, page

    create(rated, "kid")
    level(rated, "kid", "kids")
    kid = member(rated, "kid")
    wired = Wired(monkeypatch, rated)
    wired.pages["movie"] = page(card(KIDS_FILM, "Cartoon"), card(ADULT_FILM, "Thriller"), card(UNRATED_FILM, "Mystery"))
    mine = rated.get("/api/entertainment/idle").json()["slides"]
    assert {s["id"]: s["certification"] for s in mine} == {KIDS_FILM: "G", ADULT_FILM: "R", UNRATED_FILM: ""}
    wired.sheets[KIDS_FILM] = card(KIDS_FILM, "Cartoon")
    theirs = kid.get("/api/entertainment/idle").json()["slides"]
    assert [s["id"] for s in theirs] == [KIDS_FILM] and theirs[0]["certification"] == "G"


def test_recommendations_never_pick_above_the_level(rated: TestClient) -> None:
    from app import recommend

    create(rated, "kid")
    level(rated, "kid", "kids")
    state = state_of(rated)

    def row(identity: str) -> dict[str, Any]:
        return {"id": identity, "kind": "movie", "title": identity, "genres": [], "adult": False}

    public = {"hero": row(ADULT_FILM), "for_you": [row(KIDS_FILM), row(ADULT_FILM), row(UNRATED_FILM)],
              "explore": [row(TEEN_FILM), row(KIDS_SHOW)], "personalized": True}
    kept = recommend._within_level(state, "kid", public)
    assert kept["hero"] is None  # a hero above the level is no hero
    assert [r["id"] for r in kept["for_you"]] == [KIDS_FILM]
    assert [r["id"] for r in kept["explore"]] == [KIDS_SHOW]
    assert recommend._within_level(state, "admin", public) is public  # no level: the answer as it is


def test_continue_watching_and_the_next_episode_follow_the_level(rated: TestClient,
                                                                monkeypatch: pytest.MonkeyPatch) -> None:
    from types import SimpleNamespace

    from app.routers import playback

    create(rated, "kid")
    level(rated, "kid", "kids")

    async def read(state: Any, username: str) -> tuple[list[Any], list[Any]]:
        def item(identity: str) -> Any:
            return SimpleNamespace(display={"title_id": identity})

        def upcoming(identity: str) -> Any:
            return SimpleNamespace(title={"id": identity})

        return ([item(KIDS_FILM), item(ADULT_FILM), item(UNRATED_FILM), SimpleNamespace(display=None)],
                [upcoming(KIDS_SHOW), upcoming(ADULT_SHOW)])

    monkeypatch.setattr(playback, "_read_watching", read)
    items, coming = asyncio.run(playback._continue_watching(state_of(rated), "kid"))
    assert [i.display["title_id"] for i in items] == [KIDS_FILM]  # a file that names no title is unrated: hidden
    assert [n.title["id"] for n in coming] == [KIDS_SHOW]
    every, more = asyncio.run(playback._continue_watching(state_of(rated), "admin"))
    assert len(every) == 4 and len(more) == 2


def test_a_file_above_the_level_is_refused_on_every_way_to_play_it(rated: TestClient,
                                                                  monkeypatch: pytest.MonkeyPatch) -> None:
    from app import display

    rated.app.state.cs.indexer.scan()  # type: ignore[attr-defined]
    media = rated.get("/api/media?kind=video").json()["items"][0]["id"]
    create(rated, "kid")
    kid = member(rated, "kid")
    named: dict[str, Any] = {"title_id": ADULT_FILM}

    async def describe(state: Any, row: Any, cached: Any = None) -> dict[str, Any]:
        return dict(named)

    monkeypatch.setattr(display, "describe", describe)
    assert kid.get(f"/api/media/{media}/stream", headers={"Range": "bytes=0-9"}).status_code in (200, 206)  # no level yet
    level(rated, "kid", "kids")
    for path in (f"/api/media/{media}/stream", f"/api/media/{media}/display", f"/api/media/{media}"):
        refused = kid.get(path, headers={"Range": "bytes=0-9"})
        assert refused.status_code == 403, path
        assert refused.json()["detail"] == "This one is rated R. Ask a grown-up to change your ratings in Settings."
    assert kid.put(f"/api/playback/{media}", json={"position": 60, "duration": 3600}).status_code == 403
    named["title_id"] = KIDS_FILM
    assert kid.get(f"/api/media/{media}/stream", headers={"Range": "bytes=0-9"}).status_code in (200, 206)
    named["title_id"] = None  # a file TMDB can't match: no rating, fail closed
    assert kid.get(f"/api/media/{media}/stream", headers={"Range": "bytes=0-9"}).status_code == 403
    assert rated.get(f"/api/media/{media}/stream", headers={"Range": "bytes=0-9"}).status_code in (200, 206)


# --- levels: what a restricted person may not start --------------------------------------------------------------
def test_the_download_ways_in_are_closed_unless_an_allowed_title_offered_the_copy(rated: TestClient) -> None:
    create(rated, "kid")
    level(rated, "kid", "kids")
    kid = member(rated, "kid")
    magnet = "magnet:?xt=urn:btih:" + "c" * 40
    assert kid.post("/api/torrents/magnet", json={"magnet": magnet}).status_code == 403
    assert kid.post("/api/torrents/file", files={"file": ("a.torrent", b"d4:infod4:name1:aee")}).status_code in (403, 415, 422)
    said = kid.post("/api/torrents/magnet", json={"magnet": magnet})
    assert "Ask a grown-up" in said.json()["detail"]
    state = state_of(rated)
    assert not ratings.of(state).grants.get("kid")
    ratings.grant(state, "kid", {"versions": [{"torrent_url": "https://example.test/a.torrent"}]})
    ratings.require_grant(state, "kid", "https://example.test/a.torrent")  # offered to this person: allowed
    with pytest.raises(Exception, match="isn't one your ratings allow"):
        ratings.require_grant(state, "kid", "https://example.test/other.torrent")  # made up by hand: refused
    with pytest.raises(Exception, match="isn't one your ratings allow"):
        ratings.require_grant(state, "kid")  # nothing named: refused
    ratings.require_grant(state, "admin", "https://example.test/other.torrent")  # no level, no check
    create(rated, "kid2")
    level(rated, "kid2", "kids")
    with pytest.raises(Exception, match="isn't one your ratings allow"):
        ratings.require_grant(state, "kid2", "https://example.test/a.torrent")  # offered to another person: not theirs


def test_a_person_with_no_level_is_not_touched(rated: TestClient) -> None:
    create(rated, "grownup")
    other = member(rated, "grownup")
    assert ids(other.get("/api/entertainment/catalog", params={"kind": "movie"}).json()["items"]) == ids(
        rated.get("/api/entertainment/catalog", params={"kind": "movie"}).json()["items"])
    assert other.get(f"/api/entertainment/title/movie/{UNRATED_FILM}").status_code == 200


def test_privacy_one_persons_level_is_not_visible_to_another(rated: TestClient) -> None:
    create(rated, "a")
    create(rated, "b")
    level(rated, "a", "kids")
    a, b = member(rated, "a"), member(rated, "b")
    assert a.get("/api/auth/session").json()["ratings"] == "kids"
    assert b.get("/api/auth/session").json()["ratings"] == "all"
    assert b.get("/api/admin/accounts").status_code == 403  # the household's levels are the administrator's to see
    listed = {x["username"]: x["ratings"] for x in rated.get("/api/admin/accounts").json()["accounts"]}
    assert listed == {"admin": "all", "a": "kids", "b": "all"}


# --- who may change a level ---------------------------------------------------------------------------------------
def test_only_the_administrator_changes_a_level_and_no_one_lifts_their_own(authed: TestClient) -> None:
    create(authed, "kid")
    create(authed, "other")
    level(authed, "kid", "kids")
    kid = member(authed, "kid")
    assert kid.patch("/api/admin/accounts/kid", json={"ratings": "all"}).status_code == 403
    assert kid.patch("/api/admin/accounts/other", json={"ratings": "kids"}).status_code == 403
    assert kid.put("/api/admin/ratings-pin", json={"pin": "1234"}).status_code == 403
    assert ratings.level_of(state_of(authed), "kid") == "kids"
    assert authed.patch("/api/admin/accounts/kid", json={"ratings": "nonsense"}).status_code == 422
    assert authed.patch("/api/admin/accounts/ghost", json={"ratings": "kids"}).status_code == 404
    level(authed, "kid", "all")
    assert ratings.level_of(state_of(authed), "kid") == "all"


def test_a_level_survives_a_restart_and_goes_with_a_deleted_account(authed: TestClient, make_client: Any,
                                                                    settings: Any) -> None:
    from tests.conftest import login

    create(authed, "kid")
    level(authed, "kid", "older")
    fresh = make_client(settings)
    login(fresh)
    assert ratings.level_of(state_of(fresh), "kid") == "older"
    assert authed.delete("/api/admin/accounts/kid").status_code in (200, 204)
    with state_of(authed).db.connect() as conn:
        assert conn.execute("SELECT COUNT(*) FROM user_ratings WHERE username='kid'").fetchone()[0] == 0
    create(authed, "kid")  # a new account of the same name starts with no level
    assert ratings.level_of(state_of(authed), "kid") == "all"


# --- the lock on switching ----------------------------------------------------------------------------------------
def locked_household(admin: TestClient) -> TestClient:
    """A device with a kid (limited), a grown-up member and the kid active; the household PIN set to 432165."""
    device = household(admin, "kid", "mum")
    level(admin, "kid", "kids")
    assert admin.put("/api/admin/ratings-pin", json={"pin": "432165"}).status_code == 204
    sign_in(device, "mum")
    sign_in(device, "kid")
    return device


def test_a_child_cannot_tap_over_to_a_person_with_fewer_limits_without_the_key(authed: TestClient) -> None:
    device = locked_household(authed)
    session = device.get("/api/auth/session").json()
    assert {a["username"]: (a["asks"], a["pin"]) for a in session["accounts"]} == {"mum": (True, True)}  # asks; a PIN can answer
    assert device.post("/api/auth/switch", json={"username": "mum"}).status_code == 403
    assert device.post("/api/auth/switch", json={"username": "mum", "password": "999999"}).status_code == 401
    assert device.get("/api/auth/session").json()["username"] == "kid"  # still the child


def test_the_household_pin_opens_a_members_tile_and_the_admin_password_opens_it_too(authed: TestClient) -> None:
    device = locked_household(authed)
    answer = device.post("/api/auth/switch", json={"username": "mum", "password": "432165"})
    assert answer.status_code == 200, answer.text
    assert answer.json()["username"] == "mum"
    device.headers["X-CSRF-Token"] = answer.json()["csrf_token"]
    # going the other way (to the limited person) is never locked
    assert device.post("/api/auth/switch", json={"username": "kid"}).status_code == 200
    again = device.post("/api/auth/switch", json={"username": "mum", "password": ADMIN_PASSWORD})
    assert again.status_code == 200, again.text


def test_the_pin_never_opens_the_administrators_tile(authed: TestClient) -> None:
    device = household(authed, "kid")
    level(authed, "kid", "kids")
    assert authed.put("/api/admin/ratings-pin", json={"pin": "432165"}).status_code == 204
    sign_in(device, "kid")
    admin = screen(authed)
    admin.headers.setdefault("Origin", "http://testserver")
    state = state_of(authed)
    assert ratings.switch_locked(state, "admin", {"kid"}) is True
    sign_in(device, "admin", ADMIN_PASSWORD)  # the grown-up's own password signs in, as ever
    assert device.post("/api/auth/switch", json={"username": "kid"}).status_code == 200
    tiles = {a["username"]: a for a in device.get("/api/auth/session").json()["accounts"]}
    assert tiles["admin"]["asks"] is True and tiles["admin"]["pin"] is False  # the prompt asks for the password only
    refused = device.post("/api/auth/switch", json={"username": "admin", "password": "432165"})
    assert refused.status_code in (401, 403), refused.text  # a PIN is not the administrator's password


def test_wrong_pins_are_counted_and_stop_after_the_limit(authed: TestClient) -> None:
    device = locked_household(authed)
    codes = [device.post("/api/auth/switch", json={"username": "mum", "password": f"{n:06d}"}).status_code
             for n in range(8)]
    assert codes[:3] == [401, 401, 401]
    assert 429 in codes  # the same budget as wrong passwords: no guessing four digits
    assert device.post("/api/auth/switch", json={"username": "mum", "password": "432165"}).status_code == 429
    assert device.get("/api/auth/session").json()["username"] == "kid"


def test_no_one_limited_on_the_device_means_no_lock(authed: TestClient) -> None:
    device = household(authed, "mum", "dad")
    sign_in(device, "mum")
    sign_in(device, "dad")
    assert device.post("/api/auth/switch", json={"username": "mum"}).status_code == 200  # as before this change


def test_the_pin_has_a_shape_and_is_kept_hashed(authed: TestClient) -> None:
    assert authed.put("/api/admin/ratings-pin", json={"pin": "12"}).status_code == 422
    assert authed.put("/api/admin/ratings-pin", json={"pin": "abcd"}).status_code == 422
    assert authed.put("/api/admin/ratings-pin", json={"pin": "4321"}).status_code == 422  # review M2: six digits at least
    assert authed.put("/api/admin/ratings-pin", json={"pin": "123456"}).status_code == 204
    stored = state_of(authed).db.get_setting(ratings.PIN_KEY)
    assert stored and "123456" not in stored
    assert authed.get("/api/admin/accounts").json()["ratings_pin"] is True
    assert authed.put("/api/admin/ratings-pin", json={"pin": None}).status_code == 204
    assert authed.get("/api/admin/accounts").json()["ratings_pin"] is False


# --- the pieces that must not log a household's levels -------------------------------------------------------------
def test_filtering_logs_counts_never_a_level_or_a_title(rated: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    create(rated, "secretkid")
    level(rated, "secretkid", "kids")
    kid = member(rated, "secretkid")
    with caplog.at_level("DEBUG"):
        kid.get("/api/entertainment/catalog", params={"kind": "movie"})
        assert kid.get(f"/api/entertainment/title/movie/{ADULT_FILM}").status_code == 403
    mine = [r for r in caplog.records if r.name == "clearstream.ratings"]
    assert mine, "the count of what a level left out is logged"
    for record in mine:
        text = record.getMessage() + json.dumps({k: str(v) for k, v in record.__dict__.items()})
        assert "secretkid" not in text and not any(m in text for m in MOVIES[:6])
        assert '"kids"' not in text
