"""Day 48 (app/playeronly.py; docs/APP-STORE-LISTING.md "The store app"): what the App Store app gets from any server.

It says so itself (``StaticPlayer/<version>`` in every request), and the server leaves out Get & play, the search for
copies, Downloads, Add download, Auto-get and its own administration, for the administrator too. Every route is placed
below by hand, so a new one fails here until somebody decides which side it's on.
"""

from __future__ import annotations

import re
import time
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient

from app import main, playeronly
from app.attribution import record
from app.config import Settings
from app.routers.library import EMPTY_PLAYER, _files_only
from tests.conftest import FakeQbit, Upstream, login
from tests.test_d39_app_store_demo import demo_settings, reviewer, seed_dir  # noqa: F401 - fixtures
from tests.test_entertainment import seed

STORE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 StaticPlayer/1.0"}
PRIVATE = {"User-Agent": "Mozilla/5.0 (iPhone; CPU iPhone OS 18_5 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148"}
INDEX = (Path(main.STATIC_DIR) / "index.html").read_text()
MOBILE = Path(__file__).resolve().parents[1] / "mobile"

WEBKIT_IPHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 18_7 like Mac OS X) AppleWebKit/605.1.15 (KHTML, like Gecko)"
CHROME = "AppleWebKit/537.36 (KHTML, like Gecko) Chrome"
CHROME_MAC = f"Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) {CHROME}/131.0.0.0 Safari/537.36"
# What everybody else's app or browser really sends, and the file each comes from.
OTHERS = {
    # The private iPhone app, 1.0.6 (build 13) and 1.0.7 (build 14) alike: mobile/App.tsx gives its WebView no agent of
    # its own (checked below), so it sends iOS's. The string: tests/test_d5_applehevc.py IPHONE_APP, from production.
    "private iphone app, builds 13 and 14": f"{WEBKIT_IPHONE} Mobile/15E148",
    # The one request the private app makes itself: mobile/src/servers.ts checkServer, by React Native's fetch. iOS
    # writes "<name in mobile/app.json>/<build> CFNetwork/x Darwin/y"; x and y are an iOS 18's, no file here has them.
    "private iphone app's own fetch, build 13": "Static/13 CFNetwork/3826.600.41 Darwin/24.6.0",
    "private iphone app's own fetch, build 14": "Static/14 CFNetwork/3826.600.41 Darwin/24.6.0",
    # The film itself, asked for by iOS's player under that WebView (mobile/src/media.ts asks for nothing):
    # tests/test_d5_review.py test_apple_core_media_on_a_mac_is_apple.
    "iphone's video player": "AppleCoreMedia/1.0.0.22A380 (iPhone; U; CPU OS 18_0 like Mac OS X; en_us)",
    "iphone safari": f"{WEBKIT_IPHONE} Version/26.5 Mobile/15E148 Safari/604.1",  # tests/d7_followup.cjs IPHONE
    "android chrome":  # tests/test_d5_applehevc.py OTHERS
        f"Mozilla/5.0 (Linux; Android 14; Pixel 8) {CHROME}/131.0.0.0 Mobile Safari/537.36",
    "samsung tv":  # apps/tv-web/tests/e2e/tv_flow.py UAS, as the next one
        f"Mozilla/5.0 (SMART-TV; LINUX; Tizen 6.5) {CHROME}/120.0 TV Safari/537.36",
    "lg tv": f"Mozilla/5.0 (Web0S; Linux/SmartTV) {CHROME}/120.0 Safari/537.36 WebAppManager",
    # apps/android Shell.kt userAgent (the page and the TV's own player), as TvShellTest.kt has it.
    "android tv app": "Mozilla/5.0 (Linux; Android 11; HU55A6100F Build/RTT2.211108.001; wv) Chrome/157.0.8103.50 "
                      "ClearstreamTV/0.1.0 (Android; TV)",
    "desktop chrome": CHROME_MAC,  # tests/test_d5_applehevc.py CHROME_MAC
    "desktop app": f"{CHROME_MAC} ClearstreamDesktop/0.2.0",  # apps/desktop/src/main.js setUserAgent
}
# What the store app's page and answers never say. "source" alone is ours to check: a subtitle has one.
NEVER = re.compile(r"get &(amp;)? play|get missing|auto-get|download|torrent|magnet|indexer|find another copy"
                   r"|choose a version|qbittorrent|prowlarr|vpn", re.I)

# The store app gets an answer.
KEPT = """
    /api/admin/accounts GET POST
    /api/admin/accounts/{username} DELETE GET PATCH
    /api/admin/accounts/{username}/sign-out POST
    /api/admin/activity GET
    /api/admin/family GET PUT
    /api/admin/ratings-pin PUT
    /api/app/hello GET
    /api/app/pair GET
    /api/auth/add POST
    /api/auth/avatar PUT
    /api/auth/demo POST
    /api/auth/device/approve POST
    /api/auth/device/deny POST
    /api/auth/device/lookup POST
    /api/auth/device/poll POST
    /api/auth/device/start POST
    /api/auth/devices GET
    /api/auth/devices/sign-out-others POST
    /api/auth/devices/{session_id} DELETE
    /api/auth/language PUT
    /api/auth/login POST
    /api/auth/logout POST
    /api/auth/logout/all POST
    /api/auth/reauth POST
    /api/auth/session GET
    /api/auth/setup POST
    /api/auth/switch POST
    /api/auth/tv/people GET
    /api/auth/tv/switch POST
    /api/entertainment/art GET
    /api/entertainment/artwork/{identity} GET PUT
    /api/entertainment/availability/{kind}/{identity} GET
    /api/entertainment/catalog GET
    /api/entertainment/episodes GET
    /api/entertainment/genres GET
    /api/entertainment/idle GET
    /api/entertainment/recommendations GET
    /api/entertainment/recommendations/dismiss/{kind}/{identity} DELETE PUT
    /api/entertainment/recommendations/refresh POST
    /api/entertainment/suggest GET
    /api/entertainment/title/{kind}/{identity} GET
    /api/entertainment/watchlist GET
    /api/entertainment/watchlist/{kind}/{identity} DELETE PUT
    /api/free GET
    /api/free/{imdb} GET
    /api/health GET
    /api/library GET
    /api/library/forget POST
    /api/library/series/{identity}/episodes GET
    /api/media GET
    /api/media/hls/{session_id} DELETE
    /api/media/hls/{session_id}/back POST
    /api/media/hls/{session_id}/park POST
    /api/media/hls/{session_id}/stats GET
    /api/media/hls/{session_id}/{name} GET
    /api/media/reindex POST
    /api/media/screens/take-back POST
    /api/media/screens/taken GET
    /api/media/{media_id} GET
    /api/media/{media_id}/credits GET
    /api/media/{media_id}/diagnostic POST
    /api/media/{media_id}/display GET
    /api/media/{media_id}/health GET
    /api/media/{media_id}/health/check POST
    /api/media/{media_id}/health/played DELETE
    /api/media/{media_id}/health/played/confirm POST
    /api/media/{media_id}/hls GET
    /api/media/{media_id}/intro GET
    /api/media/{media_id}/playback-info GET
    /api/media/{media_id}/poster GET
    /api/media/{media_id}/preview GET
    /api/media/{media_id}/stream GET
    /api/media/{media_id}/subtitles GET
    /api/media/{media_id}/subtitles/find POST
    /api/media/{media_id}/subtitles/{track}.vtt GET
    /api/media/{media_id}/thumbnail GET
    /api/media/{media_id}/transcode GET
    /api/media/{media_id}/trickplay.json GET
    /api/media/{media_id}/trickplay/{key}/{name} GET
    /api/media/{media_id}/warm POST
    /api/playback GET
    /api/playback/fell-asleep DELETE
    /api/playback/next-up GET
    /api/playback/{media_id} DELETE GET PUT
    /api/playback/{media_id}/restore POST
    /api/playback/{media_id}/tracks PUT
    /api/screens POST
    /api/system/legal GET
    /api/system/release GET
    /api/system/status GET
    /api/title-pick GET PUT
    /api/title-pick/undo POST
    /healthz GET
    /readyz GET
"""
# It doesn't: these name a copy to get, or are the server's own settings.
REFUSED = """
    /api/admin/access GET
    /api/admin/access/cloudflare PUT
    /api/admin/access/cloudflare/connect POST
    /api/admin/access/cloudflare/disconnect POST
    /api/admin/access/health GET
    /api/admin/access/tailscale PUT
    /api/admin/access/tailscale/connect POST
    /api/admin/access/tailscale/disconnect POST
    /api/admin/access/vpn PUT
    /api/admin/access/vpn/apply POST
    /api/admin/access/vpn/test POST
    /api/admin/connectors GET
    /api/admin/connectors/{name} PUT
    /api/admin/connectors/{name}/test POST
    /api/admin/drives GET POST
    /api/admin/health GET
    /api/admin/health/fix POST
    /api/admin/smart-get GET PUT
    /api/caretaker GET PUT
    /api/caretaker/again/{action_id} POST
    /api/caretaker/library GET POST
    /api/caretaker/undo/{action_id} POST
    /api/caretaker/unused/{media_id} DELETE POST
    /api/catalogs GET PUT
    /api/catalogs/test POST
    /api/catalogs/{catalog_id} DELETE
    /api/entertainment/releases/{kind}/{identity} GET
    /api/entertainment/warm DELETE
    /api/firstrun GET
    /api/firstrun/again POST
    /api/firstrun/done POST
    /api/follows GET
    /api/follows/new GET
    /api/follows/{identity} DELETE GET PUT
    /api/follows/{identity}/missing POST
    /api/free/{imdb}/fetch POST
    /api/library/series/{identity}/plan GET
    /api/media/{media_id}/copy-refused DELETE
    /api/playback/{media_id}/copies GET
    /api/playback/{media_id}/copy-kept PUT
    /api/providers GET
    /api/ready-ahead GET PUT
    /api/ready-ahead/binge PUT
    /api/search GET
    /api/search/stream GET
    /api/smart-get GET PUT
    /api/smart-get/{identity} GET PUT
    /api/sources/public/{provider_id} PUT
    /api/sources/status GET
    /api/system/report GET
    /api/torrents GET
    /api/torrents/file POST
    /api/torrents/from-result POST
    /api/torrents/magnet POST
    /api/torrents/submissions GET
    /api/torrents/warm POST
    /api/torrents/{download_id}/front POST
    /api/torrents/{download_id}/resume POST
    /api/torrents/{info_hash} DELETE
    /api/torrents/{info_hash}/cancel POST
    /api/torrents/{info_hash}/keep POST
    /api/torrents/{info_hash}/pause POST
"""


def _pairs(listed: str) -> set[tuple[str, str]]:
    return {(method, path) for path, *methods in map(str.split, listed.strip().splitlines()) for method in methods}


def _asked(path: str) -> str:
    return re.sub(r"\{\w+(:\w+)?\}", "1", path)


@pytest.fixture
def store(authed: TestClient) -> TestClient:
    """The administrator, signed in, in the store app: the person every page would offer the most."""
    authed.headers.update(STORE)
    return authed


# --------------------------------------------------------------------------------------------------------- the routes

def test_every_route_is_placed() -> None:
    routes = {(method, route.path) for route in main._COMPILED_ROUTES  # type: ignore[attr-defined]
              for method in getattr(route, "methods", None) or () if method != "HEAD"}
    kept, refused = _pairs(KEPT), _pairs(REFUSED)
    assert not kept & refused
    assert not routes - kept - refused, "a new route: does the store app get it? (app/playeronly.py, then here)"
    assert not (kept | refused) - routes, "a route that's gone: take it out here"
    assert [r for r in kept if not playeronly.allowed(r[0], _asked(r[1]))] == []
    assert [r for r in refused if playeronly.allowed(r[0], _asked(r[1]))] == []


def test_nothing_refused_answers_even_the_administrator(store: TestClient) -> None:
    for method, path in sorted(_pairs(REFUSED)):
        resp = store.request(method, _asked(path))
        assert (resp.status_code, resp.json()["detail"]) == (404, playeronly.WORDS), (method, path)


@pytest.mark.parametrize("path", ["/tv", "/tv/", "/tv/index.html", "/static/downloads.js", "/static/./downloads.js",
                                  "/static//smart.js", "/static/x/../sources.js", "/static/%64ownloads.js"])
def test_the_files_of_the_pages_it_lacks_are_refused(store: TestClient, path: str) -> None:
    assert store.get(path, follow_redirects=False).status_code == 404


def test_every_module_named_is_a_file() -> None:
    assert [m for m in playeronly.MODULES if not (Path(main.STATIC_DIR) / m).is_file()] == []


def test_only_the_store_app_says_so(authed: TestClient) -> None:
    """A browser, a TV and the private app keep everything; a word in another header, a query or a cookie is nothing."""
    authed.headers.update(PRIVATE)
    cookies = "; ".join(f"{k}={v}" for k, v in {**authed.cookies, "player": "1"}.items())
    for headers in ({}, {"X-Static-Player": "1"}, {"Cookie": cookies}):
        assert authed.get("/api/firstrun", headers=headers).status_code == 200
    assert authed.get("/static/downloads.js").status_code == 200
    assert 'id="view-downloads"' in authed.get("/?StaticPlayer/1.0").text


@pytest.mark.parametrize("agent", OTHERS.values(), ids=OTHERS.keys())
def test_everybody_else_still_gets_everything(authed: TestClient, upstream: Upstream, fake_qbit: FakeQbit,
                                              media_root: Path, agent: str) -> None:
    """The routes, files and page the store app is refused, walked again as each app and browser people really use."""
    authed.headers.update({"User-Agent": agent})
    state = authed.app.state.cs  # type: ignore[attr-defined]
    # "1" is a real film and a real tidy-up below, so a 404 can only mean the route was refused.
    state.indexer.scan()
    with state.db.connect() as conn:
        assert conn.execute("SELECT 1 FROM media WHERE id = 1").fetchone()
        conn.execute("INSERT INTO caretaker_actions(id, kind, state, root_index, rel_path, label, at) "
                     "VALUES(1, 'prune', 'failed', 0, 'x.mkv', 'x', ?)", (time.time(),))

    seed(upstream)  # Get & play, for real: the copies of a film, then one sent to the downloader
    assert authed.get("/api/entertainment/releases/movie/tt1375666").status_code == 200
    magnet = f"magnet:?xt=urn:btih:{'b' * 40}&dn=Sita.Sings.the.Blues"
    assert authed.post("/api/torrents/magnet", json={"magnet": magnet, "attest_rights": True}).status_code == 201
    assert len(fake_qbit.added) == 1

    for method, path in sorted(_pairs(REFUSED)):
        resp = authed.request(method, _asked(path))
        assert resp.status_code != 404 and playeronly.WORDS not in resp.text, (method, path, resp.status_code)
    for name in playeronly.MODULES:
        assert authed.get(f"/static/{name}").status_code == 200, name
    for path in ("/tv", "/tv/", "/tv/index.html"):
        assert authed.get(path).status_code == 200, path

    page = authed.get("/").text
    assert page.count("data-player-only") == 0
    for name in ("view-downloads", "view-connections", "release-dialog", "active-count"):
        assert f'id="{name}"' in page, name
    assert "downloads.js" in authed.get("/sw.js").text


def test_the_private_iphone_app_names_itself_nowhere() -> None:
    """OTHERS has iOS's own agent for it, which is true only while its code sets none: the App Store app is the one that
    does, from the same files. So every mention stands behind STORE, or in the check only the store's screens call."""
    code = [MOBILE / "App.tsx", MOBILE / "app.json", *(MOBILE / "src").glob("*.ts*")]
    assert len(code) > 5
    said = {f.name: [line.strip() for line in f.read_text().splitlines() if re.search(r"user-?agent", line, re.I)] for f in code}
    assert {name: lines for name, lines in said.items() if lines} == {
        "App.tsx": ["applicationNameForUserAgent={STORE ? AGENT : undefined}"],
        "store.ts": ['"User-Agent": AGENT,'],
    }
    asks = {f.name for f in code if f.name != "store.ts" and "checkStoreServer" in f.read_text()}
    assert asks == {"StoreGate.tsx", "Welcome.tsx"}


# ----------------------------------------------------------------------------------------------------------- the page

def test_everybody_elses_page_is_the_one_it_was(authed: TestClient) -> None:
    page = playeronly.page(INDEX)
    ordinary = re.sub(r"<!--demo-->.*?<!--/demo-->", "", INDEX, flags=re.S)
    assert page == re.sub(r"<!--/?get-->", "", ordinary) and "data-player-only" not in page
    assert "Look around" in INDEX and "Look around" not in page
    assert "Look around" not in playeronly.page(INDEX, player_only=True)
    assert "Look around" in playeronly.page(INDEX, player_only=True, demo=True)
    assert len(re.findall(r"<!--get-->", INDEX)) == len(re.findall(r"<!--/get-->", INDEX)) > 5
    assert not re.search(r"<!--/?(get|tv|demo)-->", authed.get("/").text)


def test_the_store_apps_page_has_none_of_it(store: TestClient) -> None:
    text = store.get("/").text
    assert '<html data-player-only="" ' in text and "data-demo" not in text
    assert 'data-view="series"' in text or "#/series" in text  # a library has shows
    seen = re.sub(r'<symbol id="i-download".*?</symbol>', "", text, flags=re.S)  # an unused drawing in the icon sheet
    assert NEVER.findall(seen) == []
    for name in ("view-downloads", "view-connections", "release-dialog", "active-count"):
        assert name not in text, name
    assert not [m for m in playeronly.MODULES if re.search(rf"/static/{re.escape(m)}\b", text)]


def test_the_stores_worker_keeps_none_of_the_pages_it_lacks(store: TestClient) -> None:
    def keeps(headers: dict[str, str]) -> str:
        return store.get("/sw.js", headers=headers).text
    assert not [m for m in playeronly.MODULES if m in keeps(STORE)]
    assert "downloads.js" in keeps(PRIVATE)
    assert keeps(STORE) != keeps(PRIVATE)


def test_the_two_pages_are_two_etags(store: TestClient) -> None:
    mine = store.get("/")
    theirs = store.get("/", headers={**PRIVATE, "If-None-Match": mine.headers["etag"]})
    assert theirs.status_code == 200 and theirs.headers["etag"] != mine.headers["etag"]


def test_a_cache_in_front_keeps_the_two_apart(store: TestClient) -> None:
    """What the store app and a browser get differently says so, or is kept by no cache; the rest is one for both."""
    for path in ("/", "/sw.js", "/static/downloads.js", "/tv/"):
        for headers in (STORE, PRIVATE):
            assert "User-Agent" in store.get(path, headers=headers).headers["vary"], path
        again = store.get(path, headers={**STORE, "If-None-Match": store.get(path).headers.get("etag", "")})
        assert "User-Agent" in again.headers["vary"], path  # the 304 too
    for path in ("/api/library", "/api/firstrun", "/api/qbit/status"):
        for headers in (STORE, PRIVATE):
            assert "no-store" in store.get(path, headers=headers).headers["cache-control"], path
    assert "User-Agent" not in store.get("/static/app.js").headers.get("vary", "")


def test_the_demo_shows_the_same_page_to_every_visitor(reviewer: TestClient) -> None:  # noqa: F811
    for headers in (PRIVATE, STORE):
        text = reviewer.get("/", headers=headers).text
        assert '<html data-demo="" data-player-only="" ' in text
        assert "#/series" in text and "view-downloads" not in text  # the Caminandes shorts: a visitor sees a show too


# -------------------------------------------------------------------------------------------------------- the answers

def test_hello_says_this_server_leaves_them_out(client: TestClient) -> None:
    for headers in (PRIVATE, STORE):
        assert client.get("/api/app/hello", headers=headers).json()["player_only"] is True


@pytest.mark.parametrize("path", ["/api/system/status", "/api/system/legal", "/api/library", "/api/admin/activity",
                                  "/api/entertainment/recommendations",
                                  "/api/entertainment/availability/movie/tt1375666",
                                  "/api/entertainment/availability/series/tt0903747"])
def test_no_answer_offers_to_get_anything(store: TestClient, upstream: Upstream, monkeypatch: pytest.MonkeyPatch,
                                          path: str) -> None:
    seed(upstream)

    async def slate(_state: object, _user: str, *, refresh: bool = False) -> dict[str, object]:
        return {"hero": {"id": "tt1375666", "title": "Inception"}, "for_you": [], "explore": []}

    monkeypatch.setattr("app.recommend.recommendations", slate)
    resp = store.get(path)
    assert resp.status_code == 200, resp.text
    words = [v for v in _strings(resp.json()) if NEVER.search(v)]
    assert words == []


@pytest.mark.parametrize("downloads", ["ok", "vpn", "qbittorrent"])
def test_an_empty_library_says_how_to_add_films_and_no_more(store: TestClient, fake_qbit: FakeQbit,
                                                            downloads: str) -> None:
    """Whatever the server's downloads are up to: a browser hears why there are none, the store app never does."""
    if downloads != "ok":
        fake_qbit.fail_with = httpx.ConnectError("no route to qbittorrent")
        store.app.state.cs._grab_downloads = (time.monotonic(), downloads)  # type: ignore[attr-defined]
    browser = store.get("/api/library", headers=PRIVATE).json()  # first: one build answers both
    data = store.get("/api/library").json()
    assert data["items"] == [] and data["errors"] == []
    assert data["stats"]["empty"] == EMPTY_PLAYER != browser["stats"]["empty"]
    assert [v for v in _strings(data) if NEVER.search(v)] == []


def test_a_library_of_unfinished_downloads_is_empty_in_words() -> None:
    show = {"kind": "movie", "files": [], "downloading": [{"name": "x"}], "summary": {"missing": 0, "downloading": 1},
            "seasons": []}
    assert _files_only([show], {"empty": None}) == ([], {"empty": EMPTY_PLAYER, "series": 0, "movies": 0})
    here = {**show, "files": [{"id": 1}]}
    mine, stats = _files_only([show, here], {"empty": None})
    assert len(mine) == 1 and mine[0]["downloading"] == [] and stats["empty"] is None


def _strings(value: object) -> list[str]:
    if isinstance(value, dict):
        return [s for v in value.values() for s in _strings(v)]
    if isinstance(value, list):
        return [s for v in value for s in _strings(v)]
    return [value] if isinstance(value, str) else []


def test_a_title_that_isnt_here_is_just_not_here(store: TestClient, upstream: Upstream) -> None:
    seed(upstream)
    here = store.get("/api/entertainment/availability/movie/tt1375666").json()
    assert here["no_vpn"] == {"words": f"{playeronly.NOT_HERE}.", "admin": False, "free": False}
    assert here["downloads"] == []


def test_the_activity_list_is_about_people(store: TestClient) -> None:
    state = store.app.state.cs  # type: ignore[attr-defined]
    record(state.db, "admin", "add-magnet", "Some title")
    record(state.db, "admin", "create-account", "sam")
    actions = {r["action"] for r in store.get("/api/admin/activity").json()}
    assert "create-account" in actions and "add-magnet" not in actions
    assert "add-magnet" in {r["action"] for r in store.get("/api/admin/activity", headers=PRIVATE).json()}


def test_the_download_client_is_never_asked(make_client: Callable[[Settings], TestClient], settings: Settings,
                                            monkeypatch: pytest.MonkeyPatch) -> None:
    client = make_client(settings)
    login(client)
    client.headers.update(STORE)

    async def asked(*_: object, **__: object) -> None:
        raise AssertionError("the store app asked the download client")

    monkeypatch.setattr(client.app.state.cs.qbit, "torrents", asked)  # type: ignore[attr-defined]
    for path in ("/api/admin/accounts", "/api/admin/accounts/admin"):
        assert client.get(path).status_code == 200


def test_the_mark_doesnt_outlive_its_request(authed: TestClient) -> None:
    authed.get("/", headers=STORE)
    assert playeronly.asked() is False
    assert 'id="view-downloads"' in authed.get("/", headers=PRIVATE).text


def test_an_episode_on_its_way_isnt_here_yet() -> None:
    coming = {"state": "downloading", "media_id": None, "progress": 0.4, "x": 1}
    assert playeronly.settled(coming) == {"state": "missing", "media_id": None, "progress": None, "x": 1}
    assert playeronly.settled({"state": "ready"}) == {"state": "ready"}
