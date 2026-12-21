"""Day 39 (docs/APP-STORE-DEMO.md): the public demo App Review signs in to, with the free films and nothing else.

``CLEARSTREAM_DEMO=true`` (off by default) makes the server answer only from a seed folder built once
(scripts/demo/seed.py): the free films' Cinemeta details and artwork. No copyrighted title can reach a row, a search or
a poster; no torrent, indexer or download client is ever asked; the administrator's and the sources' pages are a 404.
"""

from __future__ import annotations

import asyncio
import json
import re
from collections.abc import Callable
from pathlib import Path

import httpx
import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from app import demo
from app.config import Settings
from app.db import Database
from app.freefilms import FILMS
from app.security import AuthService
from tests.conftest import login

DEMO_USER, DEMO_PASSWORD = "demo-reviewer", "a-long-demo-password-42"
COPYRIGHTED = "tt0111161"  # a title Cinemeta lists that is not a free film
POSTER = "https://images.metahub.space/poster/small/tt1254207/img"
# Three free films, as Cinemeta details them (Big Buck Bunny, Sintel: Animation; The General: Comedy).
SEEDED = {"tt1254207": ["Animation", "Comedy"], "tt1727587": ["Animation", "Fantasy"], "tt0017925": ["Comedy"]}
PNG = b"\x89PNG\r\n\x1a\n" + bytes(64)


def _seed(root: Path) -> Path:
    (root / "meta").mkdir(parents=True)
    (root / "art").mkdir()
    for film in FILMS:
        if film.imdb in SEEDED:
            meta = {"id": film.imdb, "imdb_id": film.imdb, "type": "movie", "name": film.title,
                    "releaseInfo": str(film.year), "year": str(film.year), "genres": SEEDED[film.imdb],
                    "poster": f"https://images.metahub.space/poster/small/{film.imdb}/img",
                    "description": f"{film.title}, a free film."}
            (root / "meta" / f"{film.imdb}.json").write_text(json.dumps({"meta": meta}))
    (root / "art" / "bbb.png").write_bytes(PNG)
    (root / "art" / "index.json").write_text(json.dumps({
        POSTER: {"file": "bbb.png", "type": "image/png"},
        "https://example.org/escape": {"file": "../meta/tt1254207.json", "type": "text/plain"},  # never served
    }))
    return root


@pytest.fixture
def seed_dir(tmp_path: Path) -> Path:
    return _seed(tmp_path / "seed")


@pytest.fixture
def demo_settings(settings: Settings, seed_dir: Path, tmp_path: Path) -> Settings:
    free = tmp_path / "free"
    free.mkdir()
    return Settings.model_validate({**settings.model_dump(), "demo": True, "demo_seed_dir": seed_dir,
                                    "free_dir": free, "downloads_dir": tmp_path / "no-downloads"})


@pytest.fixture
def reviewer(make_client: Callable[[Settings], TestClient], demo_settings: Settings,
             monkeypatch: pytest.MonkeyPatch) -> TestClient:
    """App Review: the demo member (not the administrator), signed in. The start-up poster encode (demo.prewarm) is
    held: an ffmpeg left running past the test's loop is a leaked transport (tests/conftest.py); its own tests below."""
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda _state, _urls: True)
    db = Database(demo_settings.db_path)
    db.initialize(owner=demo_settings.admin_username)
    AuthService(demo_settings, db).create_user(DEMO_USER, DEMO_PASSWORD)
    db.close()
    client = make_client(demo_settings)
    resp = client.post("/api/auth/login", json={"username": DEMO_USER, "password": DEMO_PASSWORD})
    assert resp.status_code == 200, resp.text
    client.headers["X-CSRF-Token"] = resp.json()["csrf_token"]
    return client


def _transport(client: TestClient) -> demo.SeedTransport:
    transport = client.app.state.cs.http._transport  # type: ignore[attr-defined]
    assert isinstance(transport, demo.SeedTransport)
    return transport


# ---------------------------------------------------------------------------------------------------- off by default

def test_the_demo_is_off_unless_asked_for(settings: Settings) -> None:
    assert Settings.model_fields["demo"].default is False
    assert settings.demo is False and settings.demo_seed_dir is None


def test_off_builds_none_of_it(make_client: Callable[[Settings], TestClient], settings: Settings) -> None:
    client = make_client(settings)
    login(client)
    assert not isinstance(client.app.state.cs.http._transport, demo.SeedTransport)  # type: ignore[attr-defined]
    assert client.get("/api/admin/accounts").status_code == 200
    assert client.app.state.cs.entertainment.lists_may_be_empty is False  # type: ignore[attr-defined]


def test_the_demo_without_its_seed_refuses_to_start(settings: Settings) -> None:
    with pytest.raises(ValidationError, match="CLEARSTREAM_DEMO_SEED_DIR"):
        Settings.model_validate({**settings.model_dump(), "demo": True})


def test_the_demo_turns_off_every_download_path_and_key(demo_settings: Settings) -> None:
    s = demo_settings
    assert s.free_films is True
    assert not (s.deadline_engine or s.race or s.greedy or s.qbit_automation or s.warmup_enabled
                or s.trickplay_enabled)
    assert s.providers_enabled == [] and s.local_index_url == "" and s.public_domain_list is None
    assert s.qbit_url.startswith("http://demo.invalid")
    assert s.opensubtitles_api_key is None and s.tmdb_api_key is None and s.fanarttv_api_key is None
    assert s.mediux_api_key is None and s.host_helper_token is None


# ------------------------------------------------------------------------------------------------------ the guard

@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/"), ("GET", "/static/app.js"), ("GET", "/healthz"),
    ("POST", "/api/auth/login"), ("POST", "/api/auth/logout"), ("GET", "/api/auth/session"),
    ("GET", "/api/entertainment/catalog"), ("GET", "/api/entertainment/title/movie/tt1254207"),
    ("PUT", "/api/entertainment/watchlist/movie/tt1254207"), ("POST", "/api/free/tt1254207/fetch"),
    ("PUT", "/api/playback/12"), ("POST", "/api/media/hls/abc/back"), ("GET", "/api/free"),
    ("POST", "/api/media/6/diagnostic"),
])
def test_the_guard_answers_what_a_reviewer_does(method: str, path: str) -> None:
    assert demo.allowed(method, path)


@pytest.mark.parametrize(("method", "path"), [
    ("GET", "/api/admin/accounts"), ("POST", "/api/admin/accounts"), ("GET", "/api/search"),
    ("GET", "/api/search/results"), ("GET", "/api/sources"), ("GET", "/api/providers"),
    ("GET", "/api/entertainment/releases/movie/tt0111161"), ("POST", "/api/smart-get/movie/tt0111161"),
    ("POST", "/api/torrents"), ("DELETE", "/api/media/12"), ("PUT", "/api/entertainment/artwork/tt1254207"),
    ("POST", "/api/auth/password"), ("GET", "/api/auth/devices"), ("POST", "/api/auth/tv/start"),
    ("PATCH", "/api/playback/12"), ("POST", "/api/free/tt0111161x/fetch"),
])
def test_the_guard_refuses_everything_else(method: str, path: str) -> None:
    assert not demo.allowed(method, path)


def test_a_refused_request_is_a_404_that_says_so(reviewer: TestClient) -> None:
    resp = reviewer.get("/api/admin/accounts")
    assert resp.status_code == 404
    assert resp.json()["detail"] == demo.NOT_IN_DEMO
    assert reviewer.post("/api/admin/accounts", json={"username": "x", "password": "y" * 12}).status_code == 404


def test_the_reviewer_is_not_the_administrator(reviewer: TestClient) -> None:
    assert reviewer.get("/api/auth/session").json()["admin"] is False


# -------------------------------------------------------------------------------------------- the seed's transport

def _ask(transport: httpx.AsyncBaseTransport, url: str, method: str = "GET") -> httpx.Response:
    async def go() -> httpx.Response:
        async with httpx.AsyncClient(transport=transport) as client:
            return await client.request(method, url)
    return asyncio.run(go())


def test_the_seed_answers_cinemeta_from_the_free_films_alone(seed_dir: Path) -> None:
    seed = demo.Seed.load(seed_dir)
    t = demo.SeedTransport(seed)
    assert [m["id"] for m in seed.metas] == ["tt1254207", "tt1727587", "tt0017925"]  # FILMS order
    assert _ask(t, "https://v3-cinemeta.strem.io/meta/movie/tt1254207.json").json()["meta"]["name"] == "Big Buck Bunny"
    assert _ask(t, f"https://v3-cinemeta.strem.io/meta/movie/{COPYRIGHTED}.json").status_code == 404
    assert _ask(t, "https://v3-cinemeta.strem.io/meta/series/tt1254207.json").status_code == 404
    top = "https://cinemeta-catalogs.strem.io/top/catalog/movie/top"
    assert [m["id"] for m in _ask(t, f"{top}.json").json()["metas"]] == list(SEEDED)
    assert [m["id"] for m in _ask(t, f"{top}/genre=Comedy.json").json()["metas"]] == ["tt1254207", "tt0017925"]
    assert _ask(t, f"{top}/genre=Comedy&skip=50.json").json()["metas"] == []
    assert _ask(t, "https://cinemeta-catalogs.strem.io/top/catalog/series/top.json").json()["metas"] == []
    found = _ask(t, "https://v3-cinemeta.strem.io/catalog/movie/top/search=big%20bunny.json").json()["metas"]
    assert [m["id"] for m in found] == ["tt1254207"]
    assert _ask(t, "https://v3-cinemeta.strem.io/catalog/movie/top/search=shawshank.json").json()["metas"] == []


def test_the_seed_serves_its_artwork_and_nothing_outside_its_folder(seed_dir: Path) -> None:
    t = demo.SeedTransport(demo.Seed.load(seed_dir))
    resp = _ask(t, POSTER)
    assert resp.content == PNG and resp.headers["content-type"] == "image/png"
    with pytest.raises(httpx.ConnectError):
        _ask(t, "https://example.org/escape")


@pytest.mark.parametrize("url", [
    "https://images.metahub.space/poster/small/tt0111161/img",
    "https://archive.org/download/BigBuckBunny_124/x.mp4",
    "https://api.themoviedb.org/3/movie/1",
    "http://rackett:9117/api",
    "https://v3-cinemeta.strem.io/catalog/movie/top.json",  # a POST below; a GET of an unknown list shape
])
def test_anything_else_never_leaves_the_box(seed_dir: Path, url: str) -> None:
    t = demo.SeedTransport(demo.Seed.load(seed_dir))
    with pytest.raises(httpx.ConnectError):
        _ask(t, url, "POST")
    assert t.refused == 1


def test_the_empty_qbittorrent_reads_empty_and_refuses_every_change() -> None:
    t = demo.EmptyQbitTransport()
    assert _ask(t, "http://demo.invalid:9/api/v2/torrents/info").json() == []
    assert _ask(t, "http://demo.invalid:9/api/v2/transfer/info").json()["dl_info_speed"] == 0
    assert _ask(t, "http://demo.invalid:9/api/v2/torrents/add", "POST").status_code == 403
    assert _ask(t, "http://demo.invalid:9/api/v2/app/setPreferences", "POST").status_code == 403


# ------------------------------------------------------------------------------------------------- the whole demo

def test_browse_and_search_show_only_free_films(reviewer: TestClient) -> None:
    page = reviewer.get("/api/entertainment/catalog").json()
    ids = {t["id"] for t in page["items"]}
    assert ids and ids <= set(SEEDED)
    assert {t["id"] for t in reviewer.get("/api/entertainment/catalog?genre=Comedy").json()["items"]} \
        <= {"tt1254207", "tt0017925"}
    assert {t["id"] for t in reviewer.get("/api/entertainment/catalog?q=sintel").json()["items"]} == {"tt1727587"}
    for q in ("shawshank", "the godfather"):
        assert all(t["id"] in SEEDED for t in reviewer.get(f"/api/entertainment/catalog?q={q}").json()["items"])


def test_a_genre_with_no_free_film_is_an_empty_page_not_an_error(reviewer: TestClient) -> None:
    resp = reviewer.get("/api/entertainment/catalog?genre=Horror")
    assert resp.status_code == 200, resp.text
    assert resp.json()["items"] == []


def test_a_copyrighted_title_is_never_shown(reviewer: TestClient) -> None:
    assert reviewer.get(f"/api/entertainment/title/movie/{COPYRIGHTED}").status_code == 404
    assert reviewer.get(f"/api/entertainment/releases/movie/{COPYRIGHTED}").status_code == 404
    assert reviewer.get("/api/entertainment/title/movie/tt1254207").json()["title"] == "Big Buck Bunny"


def test_the_free_films_list_answers(reviewer: TestClient) -> None:
    films = reviewer.get("/api/free").json()
    assert {f["id"] for f in films["films"]} == {f.imdb for f in FILMS}


def test_a_review_session_asks_nothing_outside_the_seed(reviewer: TestClient) -> None:
    """Home, Browse, a genre, search, suggestions, a title, its availability, the free list, the status page: every
    outbound request the server makes is answered from the seed (none refused, so none would have left the box)."""
    for path in ("/api/entertainment/recommendations", "/api/entertainment/catalog", "/api/entertainment/genres",
                 "/api/entertainment/catalog?genre=Animation", "/api/entertainment/catalog?q=bunny",
                 "/api/entertainment/suggest?q=bun", "/api/entertainment/title/movie/tt1254207",
                 "/api/entertainment/availability/movie/tt1254207", "/api/entertainment/watchlist", "/api/free",
                 "/api/system/status"):
        assert reviewer.get(path).status_code == 200, path
    assert _transport(reviewer).refused == 0


def test_home_says_it_is_the_demo_and_never_mentions_downloads(reviewer: TestClient) -> None:
    home = reviewer.get("/api/entertainment/recommendations").json()
    assert home["setup"]["title"] == "Welcome to the Static demo"
    words = json.dumps(home["setup"]).lower()
    assert "download" not in words and "vpn" not in words and "ask whoever" not in words
    assert home["setup"]["actions"] == [{"label": "Play Big Buck Bunny", "href": "#/title/movie/tt1254207"}]
    assert [f["id"] for f in home["free"]["films"]] == [f.imdb for f in FILMS]


def test_a_member_off_the_demo_is_still_told_whom_to_ask() -> None:
    from app import freefilms
    free = {"films": [{"id": "tt1254207", "title": "Big Buck Bunny"}]}
    hero = freefilms.setup_hero({"actions": []}, free, False)
    assert "ask whoever runs Static" in hero["text"]


def test_start_up_makes_every_seeded_picture_once(make_client: Callable[[Settings], TestClient],
                                                  demo_settings: Settings, monkeypatch: pytest.MonkeyPatch) -> None:
    """The reviewer's first Home shows posters made on this box: the seed's pictures go to the household folder at
    start-up (a miss would 307 the browser to the picture's own site)."""
    asked: list[list[str]] = []
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda _state, urls: asked.append(list(urls)) or True)
    make_client(demo_settings)
    assert asked == [[POSTER]]  # the escape entry was never loaded, so it is never made either


def test_off_makes_no_demo_pictures(make_client: Callable[[Settings], TestClient], settings: Settings,
                                    monkeypatch: pytest.MonkeyPatch) -> None:
    asked: list[object] = []
    monkeypatch.setattr(demo.artwork, "prewarm_household", lambda *a: asked.append(a) or True)
    assert demo.prewarm(make_client(settings).app.state.cs) is False
    assert asked == []


# ----- the deployment: the Compose file (text only: CI has no yaml module; nothing here starts Docker)
DEMO_COMPOSE = Path(__file__).parents[1] / "deployment" / "demo" / "docker-compose.yml"


def test_the_demo_app_has_no_way_out_of_its_box() -> None:
    """The app is on `inside` alone: internal (no route out) and with no host address on its bridge (the isolation probe
    reached the host's KDE Connect at 10.239.0.1:1716 before inhibit_ipv4). Only the door is published, on 127.0.0.1."""
    text = DEMO_COMPOSE.read_text()
    services = text.split("\nservices:\n", 1)[1].split("\nnetworks:\n", 1)[0]
    app, door = services.split("\n  door:\n", 1)
    networks = text.split("\nnetworks:\n", 1)[1]
    inside = networks.split("  inside:\n", 1)[1].split("\n  edge:\n", 1)[0]
    assert "internal: true" in inside and "com.docker.network.bridge.inhibit_ipv4: 'true'" in inside
    assert "ports:" not in app and "edge" not in app and "network_mode" not in app
    assert "CLEARSTREAM_DEMO: 'true'" in app and "read_only: true" in app and "- ALL" in app
    assert "- 127.0.0.1:${DEMO_PORT:?}:8080" in door
    for family in ("clearstream_backend", "qbittorrent:", "gluetun", "/srv/", "/mnt/", "docker.sock"):
        assert family not in text, family


DOOR_CONF = DEMO_COMPOSE.with_name("door.conf")


def test_the_door_caps_every_film_download_and_nothing_else() -> None:
    """The stream caps (2 a person, 4 in all, 192 KB/s after 512 KB) are on a film's bytes: direct play's /stream,
    /transcode and the HLS pieces. Not on the details, pictures or resume point (/api/playback/ID is JSON), which a
    player asks for while its two downloads run. Day 39: the bare /api/media list once got nginx's own 301."""
    text = DOOR_CONF.read_text()
    block = text.split("location ~ ", 1)[1].split("}", 1)[0]
    films = re.compile(block.split(" {", 1)[0])
    assert "limit_conn media_all 4;" in block and "limit_conn media_person 2;" in block
    assert "limit_rate_after 512k;" in block and "limit_rate 192k;" in block
    for path in ("/api/media/12/stream", "/api/media/12/transcode", "/api/media/hls/abc/index.m3u8",
                 "/api/media/hls/abc/seg-3.m4s"):
        assert films.match(path), path
    for path in ("/api/media", "/api/media/12", "/api/media/12/playback-info", "/api/media/12/poster",
                 "/api/media/12/trickplay/a/b.jpg", "/api/media/hls/abc/stats", "/api/playback/12",
                 "/api/playback/next-up"):
        assert not films.match(path), path
    assert "location /api/media/" not in text and "absolute_redirect off;" in text
    assert "limit_req zone=signin" in text.split("location = /api/auth/login", 1)[1].split("}", 1)[0]
