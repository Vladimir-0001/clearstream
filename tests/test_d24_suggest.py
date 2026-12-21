"""Day 24 feature: the search box's local title index (docs/PLAY-NOW.md "Day 24: instant suggestions").

``/api/entertainment/suggest`` answers from ``app/titleindex.py``: titles the catalog already answered for and the
library's, ranked library first, then names exactly as typed, then opened/shown counts, then popularity. A library
title is one with a finished file (the Library listing's rule), so a title whose only file is a download still coming
is never one, for any account (PT-13). A fake qBittorrent and a fake Cinemeta; nothing is downloaded."""

from __future__ import annotations

import asyncio
import json
import statistics
import threading
import time

import httpx
import pytest

from app import titleindex
from app.titleindex import TitleIndex
from tests.conftest import login
from tests.helpers import wait_until
from tests.test_accounts import create, member
from tests.test_d18_security import _until

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

ARRIVAL = {"id": "tt2543164", "name": "Arrival", "releaseInfo": "2016",
           "poster": "https://images.metahub.space/poster/small/tt2543164/img"}
ALIEN = {"id": "tt0078748", "name": "Alien", "releaseInfo": "1979"}
COMING = "a" * 40


def _library(client, media_root, fake_qbit):
    """Arrival on the NAS; Alien a file of the administrator's download still coming."""
    state = client.app.state.cs
    for meta in (ARRIVAL, ALIEN):
        state.entertainment._write_cache(f"/meta/movie/{meta['id']}.json", {"meta": meta})
    (media_root / "Arrival.2016.1080p.mkv").write_bytes(b"video")
    (media_root / "Alien.1979.1080p.mkv").write_bytes(b"video")
    fake_qbit.torrents[COMING] = {"hash": COMING, "name": "Alien.1979.1080p.mkv", "progress": 0.3,
                                  "state": "downloading"}
    state.indexer.scan()
    return state


def _suggest(client, q: str) -> dict:
    answer = client.get("/api/entertainment/suggest", params={"q": q})
    assert answer.status_code == 200, answer.text
    return answer.json()


def _ready(state) -> None:
    assert _until(lambda: getattr(state, "_titles", None) is not None and state._titles.ready)


def test_d24_a_title_only_downloading_for_another_account_is_no_library_suggestion(authed, media_root, fake_qbit):
    create(authed)
    rowan = member(authed)
    state = _library(authed, media_root, fake_qbit)
    assert rowan.get("/api/library").status_code == 200  # the Library listing teaches the index
    _ready(state)
    found = _suggest(rowan, "al")
    assert found["library"] == [], "the administrator's download still coming is no library title for a member"
    assert found["movie"] == [], "a title the Library looked up (a /meta/ row) is no shared suggestion either"
    assert _suggest(authed, "al")["library"] == [], "nor for the administrator: the rule is the listing's own"
    owned = _suggest(rowan, "arr")["library"]
    assert [(t["key"], t["name"], t["ready"], t["title"]["id"]) for t in owned] == [
        ("movie:tt2543164", "Arrival", True, "tt2543164")]
    # Its download finishes: the next Library read makes it a library title.
    fake_qbit.torrents[COMING]["progress"] = 1.0
    state.qbit._read_cache.clear()
    assert rowan.get("/api/library").status_code == 200
    assert [t["name"] for t in _suggest(rowan, "al")["library"]] == ["Alien"]


def test_d24_a_library_read_without_qbittorrent_teaches_no_library_title(authed, media_root, fake_qbit):
    state = _library(authed, media_root, fake_qbit)
    _suggest(authed, "al")
    _ready(state)
    fake_qbit.fail_with = httpx.ConnectError("qBittorrent is down")
    listed = authed.get("/api/library").json()
    assert {t["name"] for t in listed["items"] if t["files"]} >= {"Alien", "Arrival"}, "its files still coming look done"
    assert _suggest(authed, "al")["library"] == [] and _suggest(authed, "arr")["library"] == []


def test_d24_suggestions_answer_only_a_signed_in_viewer(client):
    assert client.get("/api/entertainment/suggest", params={"q": "du"}).status_code == 401


def _title(identity: str, name: str, year: str = "2020", kind: str = "movie", popularity: float | None = None):
    return {"id": identity, "kind": kind, "title": name, "year": year, "poster": None, "popularity": popularity}


def test_d24_ranking_library_then_exact_names_then_popularity() -> None:
    index = TitleIndex(None)
    index.learn([_title("tt0000001", "Dune", "2021", popularity=50), _title("tt0000002", "Dune", "1984", popularity=5),
                 _title("tt0000003", "Dune: Part Two", "2024", popularity=80),
                 _title("tt0000004", "Children of Dune", "2003", "series"), _title("tt0000005", "Dunkirk", "2017"),
                 _title("tt0000006", "Spider-Man", "2002"), {**_title("tt0000007", "Dune XXX"), "adult": True}])
    movies = lambda q: [(e.title, e.year) for e in index.suggest(q)["movie"]]  # noqa: E731
    assert movies("dune") == [("Dune", "2021"), ("Dune", "1984"), ("Dune: Part Two", "2024")], "exact, then popular"
    assert [e.title for e in index.suggest("dune")["series"]] == ["Children of Dune"], "a word's start matches"
    assert movies("unkirk") == [], "inside a word: no"
    assert movies("spider man") == movies("spiderman") == [("Spider-Man", "2002")]
    assert movies("dun")[0] == ("Dune: Part Two", "2024"), "no name exactly as typed: the most popular"
    index.library([_title("tt0000005", "Dunkirk", "2017")])
    assert [e.title for e in index.suggest("dun")["library"]] == ["Dunkirk"]
    index.library([])
    assert index.suggest("dun")["library"] == []


def test_d24_without_popularity_the_catalogs_own_order_ranks_namesakes() -> None:
    """Search previews carry no popularity: "The Matrix Defence" (a shorter name) listed above Reloaded (sandbox)."""
    index = TitleIndex(None)
    index.learn([_title("tt0133093", "The Matrix", "1999"), _title("tt0234215", "The Matrix Reloaded", "2003"),
                 _title("tt0242653", "The Matrix Revolutions", "2003")])
    index.learn([_title(f"tt800000{i}", f"Matrix Story {i}") for i in range(4)] + [_title("tt9000001", "The Matrix Defence", "2010")])
    assert [e.title for e in index.suggest("the matrix")["movie"]] == [
        "The Matrix", "The Matrix Reloaded", "The Matrix Revolutions", "The Matrix Defence"], "before: by name length"


def test_d24_the_index_is_bounded_and_keeps_the_library(monkeypatch) -> None:
    monkeypatch.setattr(titleindex, "MAX_TITLES", 40)
    index = TitleIndex(None)
    index.library([_title("tt1000000", "Owned Film")])
    index.learn([_title(f"tt{2000000 + i}", f"Film {i}", popularity=i) for i in range(100)])
    assert len(index.entries) <= 42 and "tt1000000" in index.entries
    assert "tt2000099" in index.entries and "tt2000000" not in index.entries, "the least popular go first"


def test_d24_learning_marks_the_index_changed_only_when_something_changed() -> None:
    index = TitleIndex(None)
    answer = [_title("tt0000001", "Dune", "2021", popularity=50), _title("tt0000002", "Dunkirk", "2017")]
    index.learn(answer)
    assert index._dirty
    index._dirty = False
    index.learn(answer)
    index.learn([answer[0], answer[0], answer[1]])  # the same, Dunkirk at a worse place: no change
    index.library([])
    assert not index._dirty, "before: every answer marked it changed (a file write every 5 min while anyone browses)"
    index.learn([_title("tt0000003", "Dune: Part Two", "2024")])
    assert index._dirty, "a title learnt is a change"
    index._dirty = False
    index.learn([{**answer[0], "popularity": 60}])
    assert index._dirty, "so is a new popularity"


def test_d24_the_file_keeps_titles_and_no_account_or_activity(tmp_path) -> None:
    path = tmp_path / "titles.json"
    index = TitleIndex(path)
    index.learn([_title("tt0000001", "Dune", "2021")])
    index.library([_title("tt0000001", "Dune", "2021")])
    index.save()
    body = json.loads(path.read_text())
    assert body == {"v": 4, "titles": [["tt0000001", "movie", "Dune", "2021", None, None, 1, 0]]}, \
        "no counts, no times, no account: names, kind, year, poster, popularity, library, place"
    good = body["titles"][0]
    path.write_text(json.dumps({"v": 4, "titles": [["tt0000002", "movie", "Dunkirk", "2017", None, None, 0, None],
                                                    ["tt0000003", "movie", "Dune", "1984", None, None, 0, "x"], good]}))
    again = TitleIndex(path)
    asyncio.run(again._load(None))
    assert list(again.entries) == ["tt0000001"] and again.entries["tt0000001"].library and again.ready, \
        "a bad row is skipped, the rest load"
    path.write_text(json.dumps({"v": 3, "titles": [["tt0000001", "movie", "Dune", "", None, None, 0, 0]]}))
    assert again._read() == (None, False), "another version's file is seeded again, never read as empty"


def test_d24_one_accounts_opens_and_searches_never_change_another_accounts_order(authed, upstream):
    """Review of #116 (privacy): member A opens a title three times and searches it on the results page; member B's
    order for the prefix is the order with no opens."""
    create(authed)
    create(authed, "sister")
    a, b = member(authed), member(authed, "sister")
    films = [{"id": f"tt{3000000 + i}", "name": name, "releaseInfo": "2001"}
             for i, name in enumerate(["Shrek", "Shrek 2", "Shrek the Third", "Shrek Forever After"])]
    for kind, metas in (("movie", films), ("series", [])):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search=shrek.json"] = (
            lambda r, metas=metas: httpx.Response(200, json={"metas": metas}))
    upstream.routes["v3-cinemeta.strem.io/meta/movie/tt3000003.json"] = (
        lambda r: httpx.Response(200, json={"meta": films[3]}))
    assert b.get("/api/entertainment/catalog", params={"kind": "movie", "q": "shrek", "suggest": "1"}).status_code == 200
    _ready(authed.app.state.cs)
    order = lambda: [t["title"] for t in _suggest(b, "shr")["movie"]]  # noqa: E731
    before = order()
    assert before[0] == "Shrek" and "Shrek Forever After" in before
    for _ in range(3):
        assert a.get("/api/entertainment/title/movie/tt3000003").status_code == 200
        assert a.get("/api/entertainment/catalog", params={"kind": "movie", "q": "shrek"}).status_code == 200
    assert order() == before, "before: A's three opens (x3) outweighed the results page's shown (x1): Forever After first"


def test_d24_the_seed_reads_browse_pages_only_never_search_answers_or_title_sheets(authed):
    """Re-review of #116: the first start read every account's cached search answers into the shared file."""
    state = authed.app.state.cs
    write = state.entertainment._write_cache
    write("/catalog/series/top.json", {"metas": [{"id": "tt5491994", "name": "Planet Earth II", "releaseInfo": "2016"}]})
    write("/catalog/series/top/genre=Documentary&skip=48.json",
          {"metas": [{"id": "tt0795176", "name": "Planet Earth", "releaseInfo": "2006"}]})
    write("/catalog/movie/top/search=planet.json", {"metas": [{"id": "tt0762125", "name": "Planet 51"}]})
    write("/meta/movie/tt0499097.json", {"meta": {"id": "tt0499097", "name": "Planet Terror"}})
    _suggest(authed, "planet")
    _ready(state)
    found = _suggest(authed, "planet")
    assert [t["title"] for t in found["series"]] == ["Planet Earth II", "Planet Earth"], "Browse places: 0, then 48"
    assert found["movie"] == [], "before: Planet 51 (a search) and Planet Terror (a title sheet) were seeded"
    assert {e.id: e.place for e in state._titles.entries.values()} == {"tt5491994": 0, "tt0795176": 48}


def _shrek(upstream) -> list[dict]:
    films = [{"id": f"tt{3000000 + i}", "name": name, "releaseInfo": "2001"}
             for i, name in enumerate(["Shrek", "Shrek 2", "Shrek the Third", "Shrek Forever After"])]
    for kind, metas in (("movie", films), ("series", [])):
        upstream.routes[f"v3-cinemeta.strem.io/catalog/{kind}/top/search=shrek.json"] = (
            lambda r, metas=metas: httpx.Response(200, json={"metas": metas}))
    upstream.routes["v3-cinemeta.strem.io/catalog/movie/top/search=obscurity diaries.json"] = (
        lambda r: httpx.Response(200, json={"metas": [{"id": "tt9999901", "name": "Obscurity Diaries"}]}))
    upstream.routes["v3-cinemeta.strem.io/catalog/series/top/search=obscurity diaries.json"] = (
        lambda r: httpx.Response(200, json={"metas": []}))
    return films


def _search(client, q: str, suggest: bool = False) -> None:
    params = {"kind": "movie", "q": q, **({"suggest": "1"} if suggest else {})}
    assert client.get("/api/entertainment/catalog", params=params).status_code == 200


def test_d24_one_accounts_search_is_suggested_to_it_never_to_another(authed, upstream):
    """Re-review of #116: member A searches "obscurity diaries"; member B typing "obsc" was offered it."""
    create(authed)
    create(authed, "sister")
    a, b = member(authed), member(authed, "sister")
    _shrek(upstream)
    _search(a, "obscurity diaries")
    _ready(authed.app.state.cs)
    assert [t["title"] for t in _suggest(a, "obsc")["movie"]] == ["Obscurity Diaries"], "A's own search suggests to A"
    assert _suggest(b, "obsc")["movie"] == [], "before: B was offered A's search"
    assert _suggest(authed, "obsc")["movie"] == [], "nor the administrator"
    state = authed.app.state.cs
    state._titles.save()
    assert "Obscurity" not in (state.settings.data_dir / "cache" / "titles.json").read_text(), "never written"


def test_d24_a_restart_forgets_an_accounts_searched_titles(make_client, settings, upstream):
    first = make_client(settings)
    login(first)
    _shrek(upstream)
    _search(first, "obscurity diaries")
    assert [t["title"] for t in _suggest(first, "obsc")["movie"]] == ["Obscurity Diaries"]
    first.app.state.cs._titles.save()
    first.__exit__(None, None, None)
    again = make_client(settings)
    login(again)
    _suggest(again, "obsc")
    _ready(again.app.state.cs)
    assert _suggest(again, "obsc")["movie"] == [], "kept in memory only"


def test_d24_sign_out_clears_an_accounts_searched_titles(authed, upstream):
    create(authed)
    _shrek(upstream)
    a = member(authed)
    _search(a, "obscurity diaries")
    assert _suggest(a, "obsc")["movie"]
    assert a.post("/api/auth/logout").status_code == 204
    a = member(authed)
    assert _suggest(a, "obsc")["movie"] == [], "before: the next sign-in on that account still had it"
    _search(a, "obscurity diaries")
    assert authed.post("/api/admin/accounts/rowan/sign-out").status_code == 204  # the administrator's sign-out
    assert _suggest(member(authed), "obsc")["movie"] == []


def test_d24_a_name_deleted_mid_search_and_made_again_is_offered_none_of_the_old_accounts_searches(authed, upstream):
    """Merge-desk review of item 6: the old account's search waits for Cinemeta; meanwhile the administrator deletes
    the account and makes the name again. Before, the late answer was learnt into the new account's store."""
    from types import SimpleNamespace

    from app.routers import admin
    from tests.test_accounts import MEMBER_PASSWORD

    create(authed)
    old = member(authed)
    _shrek(upstream)
    state, made, makers = authed.app.state.cs, [], []
    who = SimpleNamespace(username=state.settings.admin_username)

    def make_again() -> None:
        admin.create_account(admin.NewAccount(username="rowan", password=MEMBER_PASSWORD), state, who)
        made.append(True)

    def answer(request):  # Cinemeta answers only once the name has been deleted and is being made again (real routes)
        if not makers:
            # Day 41 round 6 (docs/SECURITY.md "a name is drained before it is used again"): the administrator's
            # create is a request of its own, which waits for this ended search to let go of the name. Made here, on
            # the search's own thread, it waited for itself until NAME_DRAIN_SECONDS and was refused. Listed before
            # the removal, which ends this search: its 401 can reach the test before this callback goes on.
            makers.append(threading.Thread(target=make_again, name="made-again", daemon=True))
            admin.delete_account("rowan", state, who)
            makers[0].start()
        return httpx.Response(200, json={"metas": [{"id": "tt9999901", "name": "Obscurity Diaries"}]})

    upstream.routes["v3-cinemeta.strem.io/catalog/movie/top/search=obscurity diaries.json"] = answer
    resp = old.get("/api/entertainment/catalog", params={"kind": "movie", "q": "obscurity diaries"})
    assert resp.status_code == 401, resp.text  # was 200 until day 41 round 5's response guard (middleware.AccountGuard)
    assert makers, "the search never reached Cinemeta"
    assert wait_until(lambda: makers[0].ident is not None, timeout=30), "the removal never ended"
    makers[0].join(30)
    assert made, "the name was made again while the search waited"
    assert _suggest(member(authed), "obsc")["movie"] == [], "before: the new account was offered the old one's search"


def test_d24_a_password_reset_or_disable_clears_an_accounts_searched_titles(authed, upstream):
    """Merge-desk review of item 6: both end the account's sessions by id, which ended() doesn't see."""
    from tests.test_accounts import MEMBER_PASSWORD

    create(authed)
    _shrek(upstream)
    _search(member(authed), "obscurity diaries")
    assert authed.patch("/api/admin/accounts/rowan", json={"password": MEMBER_PASSWORD + "x"}).status_code == 204
    assert _suggest(member(authed, password=MEMBER_PASSWORD + "x"), "obsc")["movie"] == [], "before: kept after a reset"
    _search(member(authed, password=MEMBER_PASSWORD + "x"), "obscurity diaries")
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": True}).status_code == 204
    assert authed.patch("/api/admin/accounts/rowan", json={"disabled": False}).status_code == 204
    assert _suggest(member(authed, password=MEMBER_PASSWORD + "x"), "obsc")["movie"] == [], "before: kept after a disable"


def test_d24_browse_pages_teach_the_shared_index_with_their_places(authed, upstream):
    films = [{"id": f"tt{3100000 + i}", "name": f"Popular Film {i}", "releaseInfo": "2020"} for i in range(4)]
    upstream.routes["cinemeta-catalogs.strem.io/top/catalog/movie/top.json"] = (
        lambda r: httpx.Response(200, json={"metas": films}))
    create(authed)
    assert authed.get("/api/entertainment/catalog", params={"kind": "movie"}).status_code == 200
    _ready(authed.app.state.cs)
    assert [t["title"] for t in _suggest(member(authed), "popular f")["movie"]] == [
        "Popular Film 0", "Popular Film 1", "Popular Film 2", "Popular Film 3"], "every account sees Browse anyway"
    assert [e.place for e in authed.app.state.cs._titles.entries.values()] == [0, 1, 2, 3]


def test_d24_a_poster_an_admin_marked_wrong_is_not_suggested(authed):
    state = authed.app.state.cs
    _suggest(authed, "fargo")  # the first ask makes the index (titleindex.of, on the app's loop)
    _ready(state)
    index = state._titles
    index.learn([{**_title("tt0000042", "Fargo", "1996"), "poster": "https://images.metahub.space/poster/small/tt0000042/img"}])
    assert _suggest(authed, "fargo")["movie"][0]["poster"]
    state.entertainment.set_art("tt0000042", {"poster": True}, "admin")
    assert _suggest(authed, "fargo")["movie"][0]["poster"] is None


def test_d24_four_thousand_titles_answer_in_milliseconds() -> None:
    index = TitleIndex(None)
    words = ["the", "dark", "star", "night", "love", "planet", "house", "king", "war", "blue"]
    index.learn([_title(f"tt{4000000 + i}", f"{words[i % 10]} {words[i // 10 % 10]} {i}", popularity=i % 97)
                 for i in range(titleindex.MAX_TITLES)])
    times = []
    for q in ["th", "the d", "pla", "king w", "zz"] * 3:
        start = time.perf_counter()
        index.suggest(q)
        times.append(time.perf_counter() - start)
    assert statistics.median(times) < 0.05, times  # x86: ~5 ms; the Jetson's arm64 CI a few times that
