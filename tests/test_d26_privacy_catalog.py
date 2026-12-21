"""Day 26, PT-88 (docs/SECURITY.md "Day 26: PT-88"): what can member B learn from the catalog's caches about member A?

The Cinemeta cache was shared. A search another account had made in the last 30 minutes answered in 2-7 ms against
73-2,454 ms cold, a title sheet another had opened in 2-4 ms against 38-247 ms, and a backdrop another's search had
pre-encoded answered 200 instead of 307 (sandbox, day 26). Two reviews then found the same leak in the work the
caches spare: a shared row, parsed title or serialized sheet another member had made, refreshed or kept recent. Now
every cache a member's request uses is its own (rows, their freshness, parsed titles, serialized sheets, images); only
household titles every member is shown (the title index: library and Browse) read the shared rows.

These tests count work (the fake Cinemeta's requests, parses, serializations, row stamps), never time it, except that
B's first ask waited at least the fake's latency (a lower bound in whole milliseconds: a slow CI host only makes it
longer)."""

from __future__ import annotations

import threading
import time
from collections import Counter
from typing import Any

import httpx
import pytest
from fastapi.testclient import TestClient

from app import artwork, display, entertainment, titleindex, watch
from app.entertainment import EntertainmentCatalog, Title, TitleKind, member_key
from app.routers import entertainment as routes
from tests.conftest import login
from tests.test_accounts import create, member
from tests.test_local_index import make_net
from tests.test_security_r5_releases import SHOW, _series

pytestmark = pytest.mark.usefixtures("fixture_account_cost")

LATENCY_MS = 120  # the fake Cinemeta's answer time
ZATHURA, CORALINE, HUGO, CRYSTAL, JUMANJI = "tt0406375", "tt0327597", "tt0970179", "tt0083791", "tt0113497"
NAMES = {ZATHURA: "Zathura: A Space Adventure", CORALINE: "Coraline", HUGO: "Hugo", CRYSTAL: "The Dark Crystal",
         JUMANJI: "Jumanji"}
BACKDROP = f"https://images.metahub.space/background/medium/{ZATHURA}/img"
SEARCH = "/catalog/movie/top/search=zathura.json"


def title_path(identity: str) -> str:
    return f"/meta/movie/{identity}.json"


TITLE = title_path(ZATHURA)


def _until(check: Any, seconds: float = 10.0) -> bool:
    deadline = time.monotonic() + seconds
    while time.monotonic() < deadline and not check():
        time.sleep(0.02)
    return bool(check())


def webp(response: httpx.Response) -> bool:
    """The member's own made copy (day 38: a miss is a 200 too, the original streamed through the NAS)."""
    return response.status_code == 200 and response.headers.get("content-type") == "image/webp"


def meta(identity: str = ZATHURA) -> dict[str, Any]:
    return {"id": identity, "imdb_id": identity, "name": NAMES[identity], "type": "movie", "releaseInfo": "2005",
            "poster": f"https://images.metahub.space/poster/small/{identity}/img",
            "background": f"https://images.metahub.space/background/medium/{identity}/img",
            "description": "A story.", "genres": ["Family"], "imdbRating": "6.2"}


def cinemeta(upstream: Any) -> Counter[str]:
    """A fake Cinemeta that takes LATENCY_MS to answer: five films, "zathura" finds one, "zathira" finds nothing (the
    typo the spelling fallback fixes). Returns its answers per path."""
    asked: Counter[str] = Counter()

    def answer(body: dict[str, Any]) -> Any:
        def handler(request: httpx.Request) -> httpx.Response:
            asked[request.url.path] += 1
            time.sleep(LATENCY_MS / 1000)
            return httpx.Response(200, json=body)
        return handler

    host = "v3-cinemeta.strem.io"
    upstream.routes[f"{host}{SEARCH}"] = answer({"metas": [meta()]})
    upstream.routes[f"{host}/catalog/movie/top/search=zathira.json"] = answer({"metas": []})
    for identity in NAMES:
        upstream.routes[f"{host}{title_path(identity)}"] = answer({"meta": meta(identity)})
    return asked


def timed(client: TestClient, method: str, path: str, **kwargs: Any) -> tuple[int, httpx.Response]:
    """The answer and how long it took, in whole milliseconds."""
    start = time.monotonic_ns()
    response = client.request(method, path, **kwargs)
    return (time.monotonic_ns() - start) // 1_000_000, response


def stamp(client: TestClient, key: str) -> float | None:
    with client.app.state.cs.db.connect() as conn:
        row = conn.execute("SELECT fetched_at FROM entertainment_cache WHERE key=?", (key,)).fetchone()
    return None if row is None else float(row[0])


@pytest.fixture
def work(monkeypatch: pytest.MonkeyPatch) -> Counter[str]:
    """Parses and serializations per title id ("parse:ID", "serialize:ID"), counted where the catalog and the title
    sheet's route do them."""
    done: Counter[str] = Counter()
    parse, dump = EntertainmentCatalog._parse_detail, Title.model_dump_json

    def counted_parse(self: EntertainmentCatalog, kind: TitleKind, identity: str, payload: Any) -> Title:
        done[f"parse:{identity}"] += 1
        return parse(self, kind, identity, payload)

    def counted_dump(self: Title, **kwargs: Any) -> str:
        done[f"serialize:{self.id}"] += 1
        return dump(self, **kwargs)

    monkeypatch.setattr(EntertainmentCatalog, "_parse_detail", counted_parse)
    monkeypatch.setattr(Title, "model_dump_json", counted_dump)
    return done


def opened(client: TestClient, identity: str, done: Counter[str], asked: Counter[str]) -> tuple[int, int, int]:
    """What one title sheet open cost: (Cinemeta asks, parses, serializations) of that title."""
    before = (asked[title_path(identity)], done[f"parse:{identity}"], done[f"serialize:{identity}"])
    assert client.get(f"/api/entertainment/title/movie/{identity}").json()["id"] == identity
    after = (asked[title_path(identity)], done[f"parse:{identity}"], done[f"serialize:{identity}"])
    return after[0] - before[0], after[1] - before[1], after[2] - before[2]


def test_b_first_search_of_a_term_a_searched_is_its_own_fetch(authed: TestClient, upstream: Any) -> None:
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    params = {"kind": "movie", "q": "zathura"}
    assert authed.get("/api/entertainment/catalog", params=params).json()["items"][0]["id"] == ZATHURA
    assert authed.get("/api/entertainment/catalog", params=params).status_code == 200
    assert asked[SEARCH] == 1  # A's repeat came from its own row: the family's own searches stay fast
    searched = stamp(authed, member_key("admin", SEARCH))
    ms, answer = timed(kid, "GET", "/api/entertainment/catalog", params=params)
    assert answer.json()["items"][0]["id"] == ZATHURA
    assert asked[SEARCH] == 2  # B's first ask went to Cinemeta, as if A had never searched
    assert ms >= LATENCY_MS
    assert stamp(authed, member_key("admin", SEARCH)) == searched  # and A's row is as it was
    assert stamp(authed, SEARCH) is None  # no shared row of anyone's search
    assert kid.get("/api/entertainment/catalog", params=params).status_code == 200
    assert asked[SEARCH] == 2  # then B's own repeat is cached too
    # Signed out, B's next sign-in starts with nothing of its own (a name made again inherits nothing).
    assert kid.post("/api/auth/logout").status_code == 204
    assert stamp(authed, member_key("kid", SEARCH)) is None
    again = member(authed, "kid")
    assert again.get("/api/entertainment/catalog", params=params).status_code == 200
    assert asked[SEARCH] == 3


def test_b_first_title_sheet_or_save_of_a_title_a_opened_is_its_own_fetch(authed: TestClient, upstream: Any) -> None:
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert authed.get(f"/api/entertainment/title/movie/{ZATHURA}").json()["id"] == ZATHURA
    assert authed.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 200
    assert asked[TITLE] == 1
    ms, answer = timed(kid, "GET", f"/api/entertainment/title/movie/{ZATHURA}")
    assert answer.json()["id"] == ZATHURA
    assert asked[TITLE] == 2
    assert ms >= LATENCY_MS
    # Another door to the same title: saving it to My List (the availability and releases routes go the same way).
    assert authed.get(f"/api/entertainment/title/movie/{CORALINE}").status_code == 200
    ms, answer = timed(kid, "PUT", f"/api/entertainment/watchlist/movie/{CORALINE}")
    assert answer.status_code == 204
    assert asked[title_path(CORALINE)] == 2
    assert ms >= LATENCY_MS
    assert kid.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 200
    assert asked[TITLE] == 2  # B's own repeat: from its own row


def test_b_first_open_costs_the_same_work_whether_or_not_a_opened_it(authed: TestClient, upstream: Any,
                                                                      work: Counter[str]) -> None:
    """Second review, blocker 2: B's first open did no parse and no serialize when A had opened the title, one of
    each when A hadn't. And A's next open costs nothing either way (blocker 1: B's open made A's next one skip work)."""
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert opened(authed, ZATHURA, work, asked) == (1, 1, 1)
    assert opened(authed, ZATHURA, work, asked) == (0, 0, 0)
    alone = opened(kid, CORALINE, work, asked)  # nobody opened it before
    after_a = opened(kid, ZATHURA, work, asked)  # A did
    assert after_a == alone == (1, 1, 1)
    assert opened(authed, ZATHURA, work, asked) == (0, 0, 0)  # A's own copies, untouched by B's open
    assert opened(authed, CORALINE, work, asked) == (1, 1, 1)  # and B's open of Coraline spared A nothing
    a_row = member_key("admin", TITLE)
    with authed.app.state.cs.db.connect() as conn:  # A's row past its day: only A's own open refreshes it
        conn.execute("UPDATE entertainment_cache SET fetched_at=? WHERE key=?", (time.time() - 2 * 86400, a_row))
    old = stamp(authed, a_row)
    assert opened(kid, ZATHURA, work, asked) == (0, 0, 0)  # B's own repeat
    assert stamp(authed, a_row) == old


def test_b_opens_never_evict_a_s_copies(authed: TestClient, upstream: Any, work: Counter[str],
                                        monkeypatch: pytest.MonkeyPatch) -> None:
    """Every cache shrunk to one entry: B's opens of two other titles still leave A's parsed title and sheet."""
    for name in ("DETAILS_KEPT", "MEMBER_DETAILS"):
        monkeypatch.setattr(entertainment, name, 1)
    monkeypatch.setattr(routes, "TITLE_BODIES", 1)
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert opened(authed, ZATHURA, work, asked) == (1, 1, 1)
    assert opened(kid, HUGO, work, asked) == (1, 1, 1)
    assert opened(kid, CRYSTAL, work, asked) == (1, 1, 1)
    assert opened(authed, ZATHURA, work, asked) == (0, 0, 0)


def test_own_household_and_my_list_titles_answer_through_an_outage_after_a_restart(
        authed: TestClient, upstream: Any, make_client: Any, settings: Any) -> None:
    """Review of PT-88: after a restart a Cinemeta outage made a member's own titles 502, and the second review the
    titles shown on Browse and Home. A member's own rows outlive the restart; a household title (in the title index)
    reads the shared row every member's household reads fill; a title in its My List with no row of its own answers
    as it saved it (PT-88b). A shared row an account-less lookup wrote (Follow's, ready-ahead's, a Get & play
    namesake's, the library resolver's) is never read for a member; a title only another member opened fails as a
    cold read does."""
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert kid.put(f"/api/entertainment/watchlist/movie/{HUGO}").status_code == 204
    assert kid.post("/api/auth/logout").status_code == 204  # its rows go; My List stays
    assert authed.put(f"/api/entertainment/watchlist/movie/{ZATHURA}").status_code == 204
    assert authed.get("/api/entertainment/suggest", params={"q": "cor"}).status_code == 200  # the index, in the app
    titleindex.of(authed.app.state.cs).learn([{"id": CORALINE, "kind": "movie", "title": "Coraline"}])  # on Browse
    assert authed.get(f"/api/entertainment/title/movie/{CORALINE}").status_code == 200
    assert asked[title_path(CORALINE)] == 1  # a household title: the shared row
    authed.app.state.cs.entertainment._write_cache(title_path(JUMANJI), {"meta": meta(JUMANJI)})  # an account-less lookup (Follow's, ready-ahead's, the library resolver's)
    titleindex.of(authed.app.state.cs).save()
    for identity in NAMES:
        upstream.routes[f"v3-cinemeta.strem.io{title_path(identity)}"] = lambda _request: httpx.Response(503)
    fresh = make_client(settings)  # a restart, during the outage
    login(fresh)

    def titles_asked() -> list[str]:
        return [r.url.path for r in upstream.requests if r.url.path.startswith("/meta/")]

    start = len(titles_asked())
    assert fresh.get(f"/api/entertainment/title/movie/{ZATHURA}").json()["id"] == ZATHURA  # A's own row
    assert titles_asked()[start:] == []  # and without waiting on Cinemeta (promise 2)
    kid = member(fresh, "kid")
    assert kid.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 502  # only A had it: cold
    assert titles_asked()[start:] == [TITLE]
    assert kid.get("/api/entertainment/suggest", params={"q": "cor"}).status_code == 200
    assert _until(lambda: fresh.app.state.cs._titles.ready)  # the title index's file is read after a restart
    assert kid.get(f"/api/entertainment/title/movie/{CORALINE}").json()["id"] == CORALINE  # on Browse: everyone's
    assert titles_asked()[start:] == [TITLE]
    assert kid.get(f"/api/entertainment/title/movie/{HUGO}").json()["id"] == HUGO  # its My List entry
    assert kid.get(f"/api/entertainment/title/movie/{JUMANJI}").status_code == 502  # not the account-less row
    assert titles_asked()[start:] == [TITLE, title_path(HUGO), title_path(JUMANJI)]


def test_every_session_ended_takes_every_member_s_caches(authed: TestClient, upstream: Any) -> None:
    cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert kid.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 200
    assert kid.get("/api/entertainment/suggest", params={"q": "zat"}).status_code == 200  # the index, in the app
    state = authed.app.state.cs
    assert stamp(authed, member_key("kid", TITLE)) is not None
    assert "kid" in state._title_bodies
    titleindex.of(state).ended(None)  # an admin password change ends every session
    assert stamp(authed, member_key("kid", TITLE)) is None and not state.entertainment._members
    assert not state._title_bodies  # PT-88b: the serialized sheets too


def test_sign_out_takes_the_member_s_serialized_sheets(authed: TestClient, upstream: Any) -> None:
    """PT-88b (round-3 review, NIT 1): up to TITLE_BODIES sheets of what a member opened outlived its sign-out."""
    cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert kid.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 200
    state = authed.app.state.cs
    assert ("movie", ZATHURA) in state._title_bodies["kid"]
    assert kid.post("/api/auth/logout").status_code == 204
    assert "kid" not in state._title_bodies


def test_a_fetch_in_flight_when_the_account_goes_writes_no_row(authed: TestClient, upstream: Any) -> None:
    """PT-88b (round-3 review, NIT 2): a member's fetch still in flight when its account was removed wrote its row
    afterwards, so a name made again in that window inherited it."""
    cinemeta(upstream)
    entered, release = threading.Event(), threading.Event()

    def held(_request: httpx.Request) -> httpx.Response:
        entered.set()
        release.wait(10)
        return httpx.Response(200, json={"meta": meta(CORALINE)})

    upstream.routes[f"v3-cinemeta.strem.io{title_path(CORALINE)}"] = held
    create(authed, "kid")
    kid = member(authed, "kid")
    opening = threading.Thread(target=kid.get, args=(f"/api/entertainment/title/movie/{CORALINE}",))
    opening.start()
    assert entered.wait(10)
    catalog = authed.app.state.cs.entertainment
    catalog.forget_account("kid")  # as the account's removal does
    release.set()
    opening.join(10)
    assert _until(lambda: not catalog._writes)
    assert stamp(authed, member_key("kid", title_path(CORALINE))) is None


def test_a_member_s_titles_never_read_a_row_an_account_less_lookup_wrote(authed: TestClient, upstream: Any,
                                                                          work: Counter[str]) -> None:
    """PT-88b (round-3 review, blocker 1): a title in the member's own stored state read the shared row, which only
    account-less lookups write, each for one member's own activity (Follow, ready-ahead, a Get & play namesake, the
    library resolver): B's open cost no Cinemeta ask once A's Follow had looked the title up."""
    asked = cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    for identity in (HUGO, CRYSTAL):
        assert kid.put(f"/api/entertainment/watchlist/movie/{identity}").status_code == 204
    assert kid.post("/api/auth/logout").status_code == 204  # its rows go; My List stays
    kid = member(authed, "kid")
    alone = opened(kid, HUGO, work, asked)
    authed.app.state.cs.entertainment._write_cache(title_path(CRYSTAL), {"meta": meta(CRYSTAL)})  # A's Follow's
    after = opened(kid, CRYSTAL, work, asked)
    assert after == alone == (1, 1, 1)


def test_what_b_opened_never_reaches_a_s_library_matches_or_download_names(authed: TestClient, upstream: Any) -> None:
    """PT-88b (round-3 review, blocker 2): ``cached_titles`` read every member's rows, so a title B opened became a
    library match and a Downloads name for A (and a namesake B opened made A's "exactly one" match two)."""
    cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    state = authed.app.state.cs

    def ids(account: str | None) -> set[str]:
        return {t.id for t in state.entertainment.cached_titles(account)}

    shared, admins = ids(None), ids("admin")
    assert kid.get(f"/api/entertainment/title/movie/{CORALINE}").status_code == 200
    assert ids(None) == shared and ids("admin") == admins and CORALINE not in admins
    assert CORALINE in ids("kid")  # its own answers still use its own rows
    names = display.catalog_names(state, "admin")
    assert not any(t.id == CORALINE for found in names.values() for t in found)


def test_a_re_created_name_starts_with_no_images(authed: TestClient, upstream: Any,
                                                monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-88b (round-3 review, the major): image files were named by username and URL, so a name deleted and made
    again was answered 200 for the old account's backdrops."""
    async def render(self: artwork.ArtCache, data: bytes, fmt: str, key: str,
                     widths: tuple[int, ...] = artwork.WIDTHS, folder: Any = None) -> None:
        folder = folder or self.directory
        folder.mkdir(parents=True, exist_ok=True)
        for width in widths:
            (folder / f"{key}-{width}.webp").write_bytes(b"RIFF\0\0\0\0WEBP" + data[:16])

    monkeypatch.setattr(artwork.ArtCache, "_render", render)
    images: list[int] = []

    def image(_request: httpx.Request) -> httpx.Response:
        images.append(1)
        return httpx.Response(200, content=b"\xff\xd8\xff" + bytes(64), headers={"content-type": "image/jpeg"})

    upstream.routes[f"images.metahub.space/background/medium/{ZATHURA}/img"] = image
    params = {"u": BACKDROP, "w": 1280}
    create(authed, "kid")
    kid = member(authed, "kid")
    assert _until(lambda: webp(kid.get("/api/entertainment/art", params=params, follow_redirects=False)))
    assert len(images) == 1
    assert kid.post("/api/auth/logout").status_code == 204
    assert authed.delete("/api/admin/accounts/kid").status_code == 204
    create(authed, "kid")
    again = member(authed, "kid")
    assert not webp(again.get("/api/entertainment/art", params=params, follow_redirects=False))  # the original
    assert _until(lambda: len(images) == 2)  # its own copy, made anew


def test_b_release_lookup_costs_the_same_with_or_without_a_s(make_client: Any, settings: Any, upstream: Any,
                                                             monkeypatch: pytest.MonkeyPatch) -> None:
    """PT-88b: ReleaseFinder kept one answer per title and episode for 10 minutes, so B's Get & play lookup of an
    episode A had just looked up came back without the sources' wait (and joined A's in flight, and pushed A's out).
    Counted in source asks."""
    net = make_net(make_client, settings, upstream)
    _series(net, upstream)
    create(net.client, "kid")
    create(net.client, "sib")
    kid, sib = member(net.client, "kid"), member(net.client, "sib")

    def asks(client: TestClient, episode: int) -> int:
        """The searches this lookup sent (the aggregate's indexer list is the server's, asked once whoever looks)."""
        before = len(net.calls)
        found = client.get(f"/api/entertainment/releases/series/{SHOW}",
                           params={"season": 1, "episode": episode, "wait": 10})
        assert found.status_code == 200 and found.json()["complete"], found.text
        return sum(1 for _, params in net.calls[before:] if params.get("t") != "indexers")

    # Each member's first lookup of the season (the local index's season answer is then its own for 5 minutes).
    alone = asks(sib, 4)  # nobody had looked up episode 5 or this season's packs
    first = asks(net.client, 5)
    assert asks(net.client, 5) == 0  # A's own repeat: its own cached answer
    assert asks(kid, 5) == alone == first > 0
    for name in ("CACHE_ENTRIES", "MEMBER_ENTRIES"):  # every cap shrunk to one entry
        monkeypatch.setattr(watch, name, 1)
    asks(kid, 1)
    asks(kid, 2)
    assert asks(net.client, 5) == 0  # B's lookups never pushed A's out


def test_b_typed_search_asks_the_local_index_whether_or_not_a_searched_the_same(make_client: Any, settings: Any,
                                                                                upstream: Any) -> None:
    """PT-88b: the local index's recent answers (5 min, by query) were shared, so B's typed search, or B's lookup of
    a season, that A had just made came back without the index's wait. Day 32 (docs/FAMILY-SAFE.md): the typed search
    route is the administrator's alone (a member gets 403), so the per-account answers are asked of the provider
    itself under each account's ``ASKING``, as a member's lookups ask it."""
    from app.providers.catalog import ASKING, LOCAL_INDEX_ID

    net = make_net(make_client, settings, upstream)
    create(net.client, "kid")
    kid = member(net.client, "kid")
    assert kid.get("/api/search", params={"q": "inception", "scope": "local"}).status_code == 403
    local = net.client.app.state.cs.registry.providers[LOCAL_INDEX_ID]

    def local_asks(who: str, q: str) -> int:
        before = len(net.asked("local"))

        async def ask() -> None:
            ASKING.set(who)
            await local.search(q, media_type=None, page=1, page_size=24)

        net.client.portal.call(ask)
        return len(net.asked("local")) - before

    alone = local_asks("kid", "sintel")
    assert local_asks("admin", "inception") == 1
    assert local_asks("admin", "inception") == 0  # A's own repeat
    assert local_asks("kid", "inception") == alone == 1


def test_b_search_is_never_respelled_into_a_title_only_a_opened(authed: TestClient, upstream: Any) -> None:
    cinemeta(upstream)
    create(authed, "kid")
    kid = member(authed, "kid")
    assert authed.get(f"/api/entertainment/title/movie/{ZATHURA}").status_code == 200
    typo = {"kind": "movie", "q": "zathira"}
    answer = kid.get("/api/entertainment/catalog", params=typo).json()
    assert answer["corrected"] is None and answer["items"] == []  # "zathura" is a word only A's sheet taught
    mine = authed.get("/api/entertainment/catalog", params=typo).json()
    assert mine["corrected"] == "zathura"  # A's own sheets still fix A's typos
    assert mine["items"][0]["id"] == ZATHURA


def test_b_gets_no_backdrop_a_search_pre_encoded(authed: TestClient, upstream: Any,
                                                 monkeypatch: pytest.MonkeyPatch) -> None:
    async def render(self: artwork.ArtCache, data: bytes, fmt: str, key: str,
                     widths: tuple[int, ...] = artwork.WIDTHS, folder: Any = None) -> None:
        """ffmpeg's part (CI has none): every width written under the key, as _render publishes them."""
        folder = folder or self.directory
        folder.mkdir(parents=True, exist_ok=True)
        for width in widths:
            (folder / f"{key}-{width}.webp").write_bytes(b"RIFF\0\0\0\0WEBP" + data[:16])

    monkeypatch.setattr(artwork.ArtCache, "_render", render)
    cinemeta(upstream)
    images: list[int] = []

    def image(_request: httpx.Request) -> httpx.Response:
        images.append(1)
        return httpx.Response(200, content=b"\xff\xd8\xff" + bytes(64), headers={"content-type": "image/jpeg"})

    upstream.routes[f"images.metahub.space/background/medium/{ZATHURA}/img"] = image
    create(authed, "kid")
    kid = member(authed, "kid")
    assert authed.get("/api/entertainment/catalog", params={"kind": "movie", "q": "zathura"}).status_code == 200
    art = artwork.cache(authed.app.state.cs)
    assert _until(lambda: len(images) == 1 and not art._making)  # A's search pre-encoded it
    params = {"u": BACKDROP, "w": 1280}
    assert webp(authed.get("/api/entertainment/art", params=params, follow_redirects=False))
    first = kid.get("/api/entertainment/art", params=params, follow_redirects=False)
    # As if nobody had seen it: the original (day 38: streamed through, 200 like a hit), while B's own copy is made.
    assert first.status_code == 200 and not webp(first)
    assert _until(lambda: len(images) == 2)  # B's own download, not A's file
    assert _until(lambda: webp(kid.get("/api/entertainment/art", params=params, follow_redirects=False)))
    assert art.path(BACKDROP, 1280, "kid") != art.path(BACKDROP, 1280, "admin")
